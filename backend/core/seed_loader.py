"""Idempotent database seed loading all 16 real Phoenix Excel files (read-only copies)."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from .config import (
    DEFAULT_RULE_CONFIG,
    PORT_MASTER_SEED,
    PORT_PAIR_RULE_SEED,
    SOURCE_DIR,
    SOURCE_FILES,
)
from .db import SessionLocal, init_db
from .engines.line_level import parse_line_level_excel
from .engines.master_parser import parse_master_data
from .engines.phase2_parser import (
    parse_demand_ledger,
    parse_dotcom_weekly,
    parse_ort_summary,
    parse_rcep_and_tubes,
    parse_weekly_wk41,
)
from .engines.pipeline import ingest_line_level_file, ingest_parsed_rows
from .engines.return_sheet import parse_factory_return
from .models import (
    DemandOrderLine,
    DotcomWeeklyPoint,
    FactoryReturnLine,
    ForecastSkuRow,
    OrderSnapshot,
    OrtSummary,
    PoLine,
    PortPairRule,
    PortWarehouse,
    RcepCooEntry,
    RuleConfig,
    SkuItemMapping,
    SkuMaster,
    TubeShipment,
)


def run_seed() -> dict[str, Any]:
    init_db()

    db = SessionLocal()
    try:
        if (
            db.query(OrderSnapshot).count() > 0
            or db.query(RuleConfig).count() > 0
            or db.query(PortWarehouse).count() > 0
        ):
            return {
                "status": "already_initialized",
                "snapshots": db.query(OrderSnapshot).count(),
            }

        # 1. Configurable rules & Port Master / Pair Rules
        for k, v in DEFAULT_RULE_CONFIG.items():
            db.add(
                RuleConfig(
                    key=k,
                    label=v.get("label", k),
                    value_json=v,
                    updated_by="SOP v2.2 默认",
                )
            )
        for pm in PORT_MASTER_SEED:
            db.add(PortWarehouse(**pm))
        for pr in PORT_PAIR_RULE_SEED:
            db.add(PortPairRule(**pr))
        db.flush()

        # 2. Master Data (Quote + Loading + Material Codes + Price enrichment)
        skus, mappings, mdm_stats = parse_master_data(
            quote_path=SOURCE_DIR / SOURCE_FILES["quote"],
            material_path=SOURCE_DIR / SOURCE_FILES["material_codes"],
            demand_path=SOURCE_DIR / SOURCE_FILES["demand_ledger"],
            dim_sanity=DEFAULT_RULE_CONFIG["dim_sanity"],
        )
        sku_id_by_key: dict[str, int] = {}
        cbm_by_item: dict[str, float] = {}
        for s in skus:
            obj = SkuMaster(**s)
            db.add(obj)
            db.flush()
            sku_id_by_key[obj.sku_key] = obj.id
        for m in mappings:
            sid = sku_id_by_key.get(m["sku_key"])
            if sid:
                db.add(
                    SkuItemMapping(
                        sku_id=sid,
                        item_number=m["item_number"],
                        market=m["market"],
                        origin_country=m["origin_country"],
                        is_active_valid=m["is_active_valid"],
                        replaced_by_item_number=m["replaced_by_item_number"],
                        note=m["note"],
                    )
                )
                s_obj = db.get(SkuMaster, sid)
                if s_obj and s_obj.cbm_booking:
                    cbm_by_item[m["item_number"]] = s_obj.cbm_booking
        db.flush()

        # 3. 12.2 Factory Return Sheets (YC 6 POs + DF 7 POs = 13 POs, 53 rows)
        yc_ret = parse_factory_return(
            SOURCE_DIR / SOURCE_FILES["yc_return"], cbm_by_item, factory_hint="YC"
        )
        df_ret = parse_factory_return(
            SOURCE_DIR / SOURCE_FILES["df_return"], cbm_by_item, factory_hint="DF"
        )
        for rr in yc_ret + df_ret:
            db.add(FactoryReturnLine(**rr))
        db.flush()

        # 4. Ingest REAL US DEC_2 baseline (mark a few historical POs as settled to demo 彩贴联络函)
        dec2_parsed = parse_line_level_excel(SOURCE_DIR / SOURCE_FILES["us_dec2"])
        # Mark PO 0130813957 (YC) & 0130813956 (DF) as example pre-settled POs so editing demos 彩贴联络函
        settled_sample = {"0130813957", "0130813956"}
        snap_dec2 = ingest_parsed_rows(
            db,
            parsed=dec2_parsed,
            code="US-DEC02-2026",
            label="美站 2026-12-02 基线真单 (69列)",
            filename=SOURCE_FILES["us_dec2"],
            source_kind="REAL",
            is_baseline=True,
            baseline_code="",
            settled_pos=settled_sample,
        )

        ingest_line_level_file(
            db,
            next(SOURCE_DIR.glob("*DEC_8*")),
            code="US-DEC08-2026",
            baseline_code=snap_dec2.code,
        )
        # 7. Real 38-col legacy US JUL_20 snapshot (proves alias mapping without brittle indexes)
        ingest_line_level_file(
            db,
            SOURCE_DIR / SOURCE_FILES["us_jul20"],
            code="US-JUL20-2026",
            label="美站 2026-07-20 旧版真单 (38列)",
            source_kind="REAL",
        )

        # 8. Real CA snapshots (AUG_7 38-col + OCT_28 69-col with diff!)
        ingest_line_level_file(
            db,
            SOURCE_DIR / SOURCE_FILES["ca_aug7"],
            code="CA-AUG07-2026",
            label="加拿大 2026-08-07 历史真单 (38列)",
            source_kind="REAL",
        )
        ingest_line_level_file(
            db,
            SOURCE_DIR / SOURCE_FILES["ca_oct28"],
            code="CA-OCT28-2026",
            label="加拿大 2026-10-28 基线真单 (69列·Type 23)",
            source_kind="REAL",
            is_baseline=True,
            baseline_code="CA-AUG07-2026",
        )

        # 9. Phase 2 real files: Demand Ledger, RCEP COO & Tubes, ORT 563-col, Scintilla Dotcom, WK41 Weekly
        demand_rows = parse_demand_ledger(SOURCE_DIR / SOURCE_FILES["demand_ledger"])
        open_fcst_by_item: dict[str, int] = defaultdict(int)
        for dr in demand_rows:
            db.add(DemandOrderLine(**dr))
            if (
                dr["is_writeoff_eligible"]
                and dr["qty_remaining"] > 0
                and dr["item_number"]
            ):
                open_fcst_by_item[dr["item_number"]] += dr["qty_remaining"]

        rcep_rows, tube_rows = parse_rcep_and_tubes(
            SOURCE_DIR / SOURCE_FILES["prod_plan"]
        )
        for rc in rcep_rows:
            db.add(RcepCooEntry(**rc))
        for tb in tube_rows:
            db.add(TubeShipment(**tb))

        ort_sum, ort_dc_counts = parse_ort_summary(
            SOURCE_DIR / SOURCE_FILES["ort_wk40"]
        )
        db.add(
            OrtSummary(
                week_code=ort_sum["week_code"],
                filename=ort_sum["filename"],
                sheet_count=ort_sum["sheet_count"],
                max_columns=ort_sum["max_columns"],
                dc_item_rows=ort_sum["dc_item_rows"],
                unique_items=ort_sum["unique_items"],
                sheets_meta_json=ort_sum["sheets_meta"],
            )
        )

        dotcom_pts = parse_dotcom_weekly(
            SOURCE_DIR / SOURCE_FILES["dotcom_sales"],
            SOURCE_DIR / SOURCE_FILES["dotcom_inv"],
        )
        db.add_all([DotcomWeeklyPoint(**p) for p in dotcom_pts])

        open_po_by_item: dict[str, int] = defaultdict(int)
        for ln in (
            db.query(PoLine)
            .filter(PoLine.snapshot_id == snap_dec2.id, PoLine.atd_date.is_(None))
            .all()
        ):
            if ln.item_number:
                open_po_by_item[ln.item_number] += ln.qty_original

        wk41_rows = parse_weekly_wk41(
            SOURCE_DIR / SOURCE_FILES["weekly_wk41"],
            ort_dc_counts,
            dotcom_pts,
            open_po_by_item,
            open_fcst_by_item,
        )
        for wr in wk41_rows:
            db.add(ForecastSkuRow(**wr))
        db.flush()

        db.flush()
        seed_business(db)
        db.commit()
        return {"status": "seeded"}
    finally:
        db.close()


def seed_business(db):
    import openpyxl

    from .batch_lock import group
    from .models import Batch, Risk, Signal, Virtual

    wb = openpyxl.load_workbook(
        SOURCE_DIR / SOURCE_FILES["ort_wk40"], read_only=True, data_only=True
    )
    ws = wb["Fcst (Item)"]
    ws.reset_dimensions()
    for r in ws.iter_rows(min_row=3, values_only=True):
        if len(r) > 50 and r[1]:
            db.add(Signal(data=dict(sku=str(r[1]), avg26=r[37], weeks=list(r[40:51]))))
    wb.close()
    for code in ("US-DEC02-2026", "US-DEC08-2026", "CA-OCT28-2026"):
        group(db, db.query(OrderSnapshot).filter_by(code=code).one(), True)
    for po, title, days, fee in [
        ("0130813953", "甩柜 · 美东舱位调整", 7, 3800),
        ("0130813954", "新品延期 · 拆柜重拼", 14, 5600),
        ("0130813956", "RevLog 延迟冲突", 3, 0),
    ]:
        b = next(b for b in db.query(Batch) if any(x["po"] == po for x in b.lines))
        from .models import Event

        db.add(
            Event(
                batch_id=b.id,
                data=dict(
                    action="risk",
                    batch_id=b.id,
                    title=title,
                    role="system",
                    demo=True,
                    status=b.status,
                ),
            )
        )
        b.stage = 6 if days == 7 else 2
        db.add(
            Risk(
                batch_id=b.id,
                data=dict(po=po, title=title, days=days, fee=fee, demo=True),
            )
        )
        db.add(
            Virtual(
                batch_id=b.id,
                data=dict(
                    order_no="V-" + po,
                    sku=b.lines[0]["sku"],
                    qty=b.lines[0]["qty"],
                    is_virtual=True,
                ),
            )
        )
    db.flush()
