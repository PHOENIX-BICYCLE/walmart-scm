"""Idempotent baseline seed (ports, conservative SOP rules) and anonymized demo dataset loader."""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.constants import DEFAULT_PORT_PAIR_RULES, DEFAULT_PORTS, DEFAULT_SYSTEM_RULES
from app.engines.rule_engine import evaluate_line_exceptions
from app.models.mdm import PortPairRule, PortWarehouse, SkuItemMapping, SkuMaster, SystemRule
from app.models.order import PoLine

# Non-sensitive geometric loading specs only (NO real FOB, Net FOB, Store cost, or invoice prices)
DEMO_SKUS = [
    {
        "vendor_stock_nbr": "DEMO-EB-FOLD20",
        "ea_material_code": "EA-DEMO-01",
        "frame_model_key": "FRM-FOLD20",
        "product_desc": "20IN CC FOLDING E-BIKE",
        "brand": "Concord",
        "category": "EBIKE",
        "factory_code": "YC",
        "default_loading_port": "NINGBO",
        "channel_attr": "OMNI",
        "season": "SS26",
        "is_new_item": False,
        "lead_time_days": 90,
        "box_l_cm": 96.0,
        "box_w_cm": 39.5,
        "box_h_cm": 73.0,
        "gross_weight_kg": 26.5,
        "net_weight_kg": 20.5,
        "cbm_booking": 0.275576,
        "std_load_40hq": 258,
        "std_load_40gp": 210,
        "units_per_row": 21,
        "allow_top_fill": False,
        "is_accessory_filler": False,
        "mappings": [
            {"market": "US", "item_number": "677619099", "origin_country": "ID", "is_active_valid": True},
            {"market": "US", "item_number": "664710029", "origin_country": "CN", "is_active_valid": False, "replaced_by_item_number": "677619099"},
        ],
    },
    {
        "vendor_stock_nbr": "DEMO-EB-STEP27",
        "ea_material_code": "EA-DEMO-02",
        "frame_model_key": "FRM-STEP27",
        "product_desc": "27.5M CC E-STEP THRU",
        "brand": "Concord",
        "category": "EBIKE",
        "factory_code": "YC",
        "default_loading_port": "NINGBO",
        "channel_attr": "OMNI",
        "season": "SS26",
        "is_new_item": False,
        "lead_time_days": 90,
        "box_l_cm": 147.0,
        "box_w_cm": 22.5,
        "box_h_cm": 87.0,
        "gross_weight_kg": 29.5,
        "net_weight_kg": 22.5,
        "cbm_booking": 0.2877525,
        "std_load_40hq": 240,
        "std_load_40gp": 200,
        "units_per_row": 30,
        "allow_top_fill": False,
        "is_accessory_filler": False,
        "mappings": [
            {"market": "US", "item_number": "677619100", "origin_country": "ID", "is_active_valid": True},
        ],
    },
    {
        "vendor_stock_nbr": "DEMO-EB-COMM27",
        "ea_material_code": "EA-DEMO-03",
        "frame_model_key": "FRM-COMM27",
        "product_desc": "27.5M CC E-COMMUTER",
        "brand": "Concord",
        "category": "EBIKE",
        "factory_code": "YC",
        "default_loading_port": "NINGBO",
        "channel_attr": "OMNI",
        "season": "SS26",
        "is_new_item": False,
        "lead_time_days": 90,
        "box_l_cm": 147.0,
        "box_w_cm": 22.5,
        "box_h_cm": 87.0,
        "gross_weight_kg": 30.5,
        "net_weight_kg": 23.0,
        "cbm_booking": 0.2877525,
        "std_load_40hq": 240,
        "std_load_40gp": 200,
        "units_per_row": 30,
        "allow_top_fill": False,
        "is_accessory_filler": False,
        "mappings": [
            {"market": "US", "item_number": "677619101", "origin_country": "ID", "is_active_valid": True},
            {"market": "US", "item_number": "664710020", "origin_country": "CN", "is_active_valid": False, "replaced_by_item_number": "677619101"},
        ],
    },
    {
        "vendor_stock_nbr": "DEMO-EB-FAT26",
        "ea_material_code": "EA-DEMO-04",
        "frame_model_key": "FRM-FAT26",
        "product_desc": "26IN OZT FAT E-BIKE",
        "brand": "Ozark Trail",
        "category": "EBIKE",
        "factory_code": "YC",
        "default_loading_port": "NINGBO",
        "channel_attr": "OMNI",
        "season": "SS26",
        "is_new_item": False,
        "lead_time_days": 90,
        "box_l_cm": 158.0,
        "box_w_cm": 32.0,
        "box_h_cm": 88.0,
        "gross_weight_kg": 43.0,
        "net_weight_kg": 33.5,
        "cbm_booking": 0.458832,
        "std_load_40hq": 146,
        "std_load_40gp": 124,
        "units_per_row": 20,
        "allow_top_fill": False,
        "is_accessory_filler": False,
        "mappings": [
            {"market": "US", "item_number": "677766873", "origin_country": "ID", "is_active_valid": True},
        ],
    },
    {
        "vendor_stock_nbr": "DEMO-EB-CARGO20",
        "ea_material_code": "EA-DEMO-05",
        "frame_model_key": "FRM-CARGO20",
        "product_desc": "20IN CC CARGO E-BIKE",
        "brand": "Concord",
        "category": "EBIKE",
        "factory_code": "YC",
        "default_loading_port": "NINGBO",
        "channel_attr": "DOTCOM",
        "season": "SS27",
        "is_new_item": True,
        "lead_time_days": 90,
        "box_l_cm": 142.0,
        "box_w_cm": 28.0,
        "box_h_cm": 79.0,
        "gross_weight_kg": 36.0,
        "net_weight_kg": 28.0,
        "cbm_booking": 0.33462,
        "std_load_40hq": 195,
        "std_load_40gp": 165,
        "units_per_row": 24,
        "allow_top_fill": False,
        "is_accessory_filler": False,
        "mappings": [
            {"market": "US", "item_number": "677619109", "origin_country": "ID", "is_active_valid": True},
        ],
    },
    {
        "vendor_stock_nbr": "DEMO-PD-M2RIDGE",
        "product_desc": "OZT 27.5IN M.2 RIDGE S",
        "brand": "Ozark Trail",
        "category": "PEDAL",
        "factory_code": "DF",
        "default_loading_port": "SHANGHAI",
        "channel_attr": "OMNI",
        "season": "SS26",
        "is_new_item": False,
        "lead_time_days": 60,
        "cbm_booking": 0.252,
        "std_load_40hq": 264,
        "std_load_40gp": 225,
        "units_per_row": 33,
        "allow_top_fill": True,
        "is_accessory_filler": False,
        "mappings": [
            {"market": "US", "item_number": "677770296", "origin_country": "ID", "is_active_valid": True},
        ],
    },
    {
        "vendor_stock_nbr": "DEMO-PD-MTB29L",
        "product_desc": "29IN OZT MTB L",
        "brand": "Ozark Trail",
        "category": "PEDAL",
        "factory_code": "DF",
        "default_loading_port": "SHANGHAI",
        "channel_attr": "OMNI",
        "season": "SS26",
        "is_new_item": False,
        "lead_time_days": 60,
        "cbm_booking": 0.282,
        "std_load_40hq": 240,
        "std_load_40gp": 204,
        "units_per_row": 30,
        "allow_top_fill": True,
        "is_accessory_filler": False,
        "mappings": [
            {"market": "US", "item_number": "678769246", "origin_country": "ID", "is_active_valid": True},
        ],
    },
    {
        "vendor_stock_nbr": "DEMO-PD-GRAV700M",
        "product_desc": "700C OZT GRAVEL MD",
        "brand": "Ozark Trail",
        "category": "PEDAL",
        "factory_code": "DF",
        "default_loading_port": "SHANGHAI",
        "channel_attr": "OMNI",
        "season": "SS26",
        "is_new_item": False,
        "lead_time_days": 60,
        "cbm_booking": 0.238,
        "std_load_40hq": 288,
        "std_load_40gp": 244,
        "units_per_row": 36,
        "allow_top_fill": True,
        "is_accessory_filler": False,
        "mappings": [
            {"market": "US", "item_number": "677791082", "origin_country": "ID", "is_active_valid": True},
        ],
    },
    {
        "vendor_stock_nbr": "DEMO-PD-FLAT700",
        "product_desc": "700C OZT FLAT BAR GRAVEL",
        "brand": "Ozark Trail",
        "category": "PEDAL",
        "factory_code": "DF",
        "default_loading_port": "SHANGHAI",
        "channel_attr": "STORE",
        "season": "SS26",
        "is_new_item": False,
        "lead_time_days": 60,
        "cbm_booking": 0.235,
        "std_load_40hq": 288,
        "std_load_40gp": 244,
        "units_per_row": 36,
        "allow_top_fill": True,
        "is_accessory_filler": False,
        "mappings": [
            {"market": "US", "item_number": "677770290", "origin_country": "ID", "is_active_valid": True},
        ],
    },
    {
        "vendor_stock_nbr": "DEMO-ACC-DROPPER",
        "product_desc": "OZT DROPPER POST",
        "brand": "Ozark Trail",
        "category": "ACCESSORY",
        "factory_code": "DF",
        "default_loading_port": "SHANGHAI",
        "channel_attr": "OMNI",
        "season": "SS26",
        "is_new_item": False,
        "lead_time_days": 60,
        "cbm_booking": 0.012,
        "std_load_40hq": None,
        "std_load_40gp": None,
        "units_per_row": None,
        "allow_top_fill": True,
        "is_accessory_filler": True,
        "mappings": [
            {"market": "US", "item_number": "682638340", "origin_country": "ID", "is_active_valid": True},
        ],
    },
]


def seed_baseline(db: Session) -> None:
    """Ensure ports, conservative port pair rules, and configurable system rules always exist."""
    existing_ports = {p.port_code for p in db.scalars(select(PortWarehouse)).all()}
    for pdata in DEFAULT_PORTS:
        if pdata["port_code"] not in existing_ports:
            db.add(PortWarehouse(**pdata))

    existing_pairs = {
        (r.market, r.port_code_a, r.port_code_b) for r in db.scalars(select(PortPairRule)).all()
    }
    for mkt, pa, pb, rtype, allow_e, allow_p, need_app, notes in DEFAULT_PORT_PAIR_RULES:
        if (mkt, pa, pb) not in existing_pairs:
            db.add(PortPairRule(
                market=mkt,
                port_code_a=pa,
                port_code_b=pb,
                rule_type=rtype,
                allow_ebike=allow_e,
                allow_pedal=allow_p,
                need_mini_approval=need_app,
                notes=notes,
            ))

    existing_rules = {r.rule_key for r in db.scalars(select(SystemRule)).all()}
    for rdata in DEFAULT_SYSTEM_RULES:
        if rdata["rule_key"] not in existing_rules:
            db.add(SystemRule(**rdata))

    db.commit()


def seed_demo_dataset(db: Session) -> dict[str, int]:
    """Load non-sensitive sample SKUs and anonymized US/CA PO lines for immediate verification."""
    seed_baseline(db)
    sku_added = 0
    mapping_added = 0

    for item_spec in DEMO_SKUS:
        spec = {k: v for k, v in item_spec.items() if k != "mappings"}
        sku = db.scalar(select(SkuMaster).where(SkuMaster.vendor_stock_nbr == spec["vendor_stock_nbr"]))
        if sku is None:
            sku = SkuMaster(**spec)
            db.add(sku)
            db.flush()
            sku_added += 1
        for mp in item_spec["mappings"]:
            exists = db.scalar(
                select(SkuItemMapping).where(
                    SkuItemMapping.market == mp["market"],
                    SkuItemMapping.item_number == mp["item_number"],
                )
            )
            if exists is None:
                db.add(SkuItemMapping(sku_id=sku.id, **mp))
                mapping_added += 1
    db.flush()

    base_ship = date.today() + timedelta(days=52)  # Triggers <60d/90d SLA visibility realistically
    sample_pos = [
        # YC E-Bike batch mirroring 40HQ full-peeling & row-slice packing (21 / 30 multiples)
        ("US", "DEMO-YC-1001", "1", 40, "POSREPWK16", "677619099", "6061", "STATESBORO-STORAGE", "STATESBORO_40", 86, base_ship, False, False),
        ("US", "DEMO-YC-1001", "2", 40, "POSREPWK16", "677619100", "6061", "STATESBORO-STORAGE", "STATESBORO_40", 64, base_ship, False, False),
        ("US", "DEMO-YC-1001", "3", 40, "POSREPWK16", "677766873", "6061", "STATESBORO-STORAGE", "STATESBORO_40", 206, base_ship, False, False),
        ("US", "DEMO-YC-1002", "1", 40, "POSREPWK14", "677619099", "7042", "HOUSTON STORAGE", "HOUSTON_40", 102, base_ship, False, False),
        ("US", "DEMO-YC-1002", "2", 40, "POSREPWK14", "677619100", "7042", "HOUSTON STORAGE", "HOUSTON_40", 16, base_ship, False, False),
        ("US", "DEMO-YC-1002", "3", 40, "POSREPWK14", "677766873", "7042", "HOUSTON STORAGE", "HOUSTON_40", 77, base_ship, False, False),
        ("US", "DEMO-YC-1003", "1", 40, "POSREPWK15", "677619099", "8980", "RIDGEVILLE SC STORAGE", "RIDGEVILLE_40", 130, base_ship, False, False),
        ("US", "DEMO-YC-1003", "2", 40, "POSREPWK15", "677619100", "8980", "RIDGEVILLE SC STORAGE", "RIDGEVILLE_40", 50, base_ship, False, False),
        ("US", "DEMO-YC-1003", "3", 40, "POSREPWK15", "677766873", "8980", "RIDGEVILLE SC STORAGE", "RIDGEVILLE_40", 67, base_ship, False, False),
        # Special cross-type pairing case: Elwood Storage (7078) + Midwest Flow (2972) -> requires Mini approval
        ("US", "DEMO-YC-1004", "1", 40, "POSREPWK12", "677766873", "7078", "ELWOOD STORAGE", "ELWOOD_40", 80, base_ship, False, False),
        ("US", "DEMO-YC-1005", "1", 43, "OLREPWK12", "677619099", "2972", "MIDWEST FLOW-WC", "MIDWEST_43", 105, base_ship + timedelta(days=3), False, False),
        # Legacy CN origin Item mismatch (dispatch blocked, still visible for FCL planning)
        ("US", "DEMO-YC-1006", "1", 40, "POSREPWK15", "664710020", "6060", "EASTVALE-STORAGE", "EASTVALE_40", 60, base_ship + timedelta(days=2), False, False),
        # Settled PO example (shows color-sticker liaison letter prompt under CLEAR_BACKLOG)
        ("US", "DEMO-YC-1007", "1", 40, "POSREPWK15", "677766873", "6060", "EASTVALE-STORAGE", "EASTVALE_40", 102, base_ship + timedelta(days=1), True, False),
        # New SS27 premature reorder exception
        ("US", "DEMO-YC-1008", "1", 43, "OLREPWK18", "677619109", "7058", "EASTVALE-FLOW", "EASTVALE_43", 45, base_ship + timedelta(days=20), False, False),
        # DF Pedal batch with accessory tail-gap filler (OZT DROPPER POST) & locked BIKMOD line
        ("US", "DEMO-DF-2001", "1", 40, "POSREPWK14", "677770296", "7042", "HOUSTON STORAGE", "HOUSTON_40", 225, base_ship, False, False),
        ("US", "DEMO-DF-2001", "2", 40, "POSREPWK14", "678769246", "7042", "HOUSTON STORAGE", "HOUSTON_40", 137, base_ship, False, False),
        ("US", "DEMO-DF-2001", "3", 40, "POSREPWK14", "677791082", "7042", "HOUSTON STORAGE", "HOUSTON_40", 89, base_ship, False, False),
        ("US", "DEMO-DF-2001", "4", 40, "POSREPWK14", "677770290", "7042", "HOUSTON STORAGE", "HOUSTON_40", 26, base_ship, False, False),
        ("US", "DEMO-DF-2001", "5", 40, "POSREPWK14", "682638340", "7042", "HOUSTON STORAGE", "HOUSTON_40", 50, base_ship, False, False),
        # Locked BIKMOD event code + channel mismatch (STORE on PO Type 43)
        ("US", "DEMO-DF-2002", "1", 43, "BIKMODWK14", "677770290", "7059", "HOUSTON FLOW", "HOUSTON_43", 36, base_ship + timedelta(days=3), False, True),
    ]

    po_added = 0
    exc_added = 0
    for mkt, po_nbr, line_nbr, po_type, ev, item_nbr, whse, dest, pcode, qty, sdate, settled, locked in sample_pos:
        if db.scalar(select(PoLine).where(PoLine.market == mkt, PoLine.po_nbr == po_nbr, PoLine.po_line_nbr == line_nbr)):
            continue
        mp = db.scalar(select(SkuItemMapping).where(SkuItemMapping.market == mkt, SkuItemMapping.item_number == item_nbr))
        sku = db.get(SkuMaster, mp.sku_id) if mp else None
        po = PoLine(
            market=mkt,
            dept_nbr="07",
            po_nbr=po_nbr,
            po_line_nbr=line_nbr,
            po_type=po_type,
            event_code=ev,
            season=sku.season if sku else "SS26",
            buyer_name="BUYER_DEMO (US D07)",
            po_create_date=date.today() - timedelta(days=2),
            item_number=item_nbr,
            vendor_stock_nbr=sku.vendor_stock_nbr if sku else None,
            product_desc=sku.product_desc if sku else item_nbr,
            sku_id=sku.id if sku else None,
            category=sku.category if sku else "PEDAL",
            factory_code=sku.factory_code if sku else "DF",
            loading_port=sku.default_loading_port if sku else "SHANGHAI",
            origin_country=mp.origin_country if mp else "ID",
            whse_nbr=whse,
            destination_raw=dest,
            port_code=pcode,
            qty_original=qty,
            qty_latest=qty,
            ship_date_original=sdate,
            ship_date_latest=sdate,
            instore_date_original=sdate + timedelta(days=50),
            status="RECEIVED",
            is_settled=settled,
            is_locked=locked,
        )
        db.add(po)
        db.flush()
        excs = evaluate_line_exceptions(db, po, None, sku, mp, [], False, None)
        po_added += 1
        exc_added += len(excs)

    db.commit()
    return {"skus_added": sku_added, "mappings_added": mapping_added, "po_lines_added": po_added, "exceptions_added": exc_added}
