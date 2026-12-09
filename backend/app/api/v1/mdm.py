"""Master Data Management (SKUs, CN/ID/KH item mappings, ports, port pair rules, system rules)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.database import get_db
from app.engines.excel_io import parse_wm_quote_workbook
from app.engines.rule_engine import sync_pair_rules_from_system_rule
from app.models.mdm import PortPairRule, PortWarehouse, SkuItemMapping, SkuMaster, SystemRule
from app.models.order import UploadSnapshot
from app.models.revision import AuditLog
from app.schemas import (
    ItemMappingIn,
    ItemMappingOut,
    PortIn,
    PortOut,
    PortPairRuleIn,
    PortPairRuleOut,
    PortPairRulePatch,
    SkuIn,
    SkuOut,
    SystemRuleOut,
    SystemRulePatch,
)

router = APIRouter()


@router.get("/skus", response_model=list[SkuOut])
def list_skus(q: str = "", factory_code: str = "", db: Session = Depends(get_db)):
    stmt = select(SkuMaster).options(selectinload(SkuMaster.item_mappings)).order_by(SkuMaster.factory_code, SkuMaster.vendor_stock_nbr)
    if factory_code:
        stmt = stmt.where(SkuMaster.factory_code == factory_code.upper())
    rows = db.scalars(stmt).all()
    if q:
        ql = q.strip().lower()
        rows = [
            r for r in rows
            if ql in r.vendor_stock_nbr.lower()
            or ql in r.product_desc.lower()
            or any(ql in m.item_number.lower() for m in r.item_mappings)
        ]
    return rows


@router.post("/skus", response_model=SkuOut)
def create_sku(payload: SkuIn, db: Session = Depends(get_db)):
    exists = db.scalar(select(SkuMaster).where(SkuMaster.vendor_stock_nbr == payload.vendor_stock_nbr))
    if exists:
        raise HTTPException(status_code=409, detail=f"款号 {payload.vendor_stock_nbr} 已存在")
    sku = SkuMaster(**payload.model_dump())
    db.add(sku)
    db.add(AuditLog(entity_type="SKU", entity_id=payload.vendor_stock_nbr, action="CREATE", detail_json={"category": payload.category}))
    db.commit()
    db.refresh(sku)
    return sku


@router.put("/skus/{sku_id}", response_model=SkuOut)
def update_sku(sku_id: int, payload: SkuIn, db: Session = Depends(get_db)):
    sku = db.get(SkuMaster, sku_id)
    if not sku:
        raise HTTPException(status_code=404, detail="SKU 不存在")
    for k, v in payload.model_dump().items():
        setattr(sku, k, v)
    db.add(AuditLog(entity_type="SKU", entity_id=sku.vendor_stock_nbr, action="UPDATE", detail_json={"std_load_40hq": sku.std_load_40hq, "units_per_row": sku.units_per_row}))
    db.commit()
    return db.scalar(select(SkuMaster).options(selectinload(SkuMaster.item_mappings)).where(SkuMaster.id == sku_id))


@router.delete("/skus/{sku_id}")
def delete_sku(sku_id: int, db: Session = Depends(get_db)):
    sku = db.get(SkuMaster, sku_id)
    if not sku:
        raise HTTPException(status_code=404, detail="SKU 不存在")
    code = sku.vendor_stock_nbr
    db.delete(sku)
    db.add(AuditLog(entity_type="SKU", entity_id=code, action="DELETE"))
    db.commit()
    return {"deleted": True}


@router.post("/skus/{sku_id}/mappings", response_model=ItemMappingOut)
def upsert_item_mapping(sku_id: int, payload: ItemMappingIn, db: Session = Depends(get_db)):
    sku = db.get(SkuMaster, sku_id)
    if not sku:
        raise HTTPException(status_code=404, detail="SKU 不存在")
    existing = db.scalar(
        select(SkuItemMapping).where(
            SkuItemMapping.market == payload.market.upper(),
            SkuItemMapping.item_number == payload.item_number.strip(),
        )
    )
    if existing:
        for k, v in payload.model_dump().items():
            setattr(existing, k, v)
        existing.sku_id = sku_id
        mp = existing
    else:
        mp = SkuItemMapping(sku_id=sku_id, **payload.model_dump())
        db.add(mp)
    db.add(AuditLog(entity_type="ITEM_MAPPING", entity_id=payload.item_number, action="UPSERT", detail_json=payload.model_dump()))
    db.commit()
    db.refresh(mp)
    return mp


@router.delete("/mappings/{mapping_id}")
def delete_item_mapping(mapping_id: int, db: Session = Depends(get_db)):
    mp = db.get(SkuItemMapping, mapping_id)
    if not mp:
        raise HTTPException(status_code=404, detail="Item 映射不存在")
    db.delete(mp)
    db.commit()
    return {"deleted": True}


@router.post("/skus/import-wm-quote")
async def import_wm_quote(file: UploadFile = File(...), db: Session = Depends(get_db)):
    content = await file.read()
    try:
        parsed = parse_wm_quote_workbook(content)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"解析 WM quote 表失败：{exc}") from exc

    sku_created, sku_updated, map_upserted = 0, 0, 0
    for sdata in parsed["skus"]:
        vendor = sdata["vendor_stock_nbr"]
        sku = db.scalar(select(SkuMaster).where(SkuMaster.vendor_stock_nbr == vendor))
        if sku is None:
            db.add(SkuMaster(**sdata))
            sku_created += 1
        else:
            for k, v in sdata.items():
                if v is not None and k != "vendor_stock_nbr":
                    setattr(sku, k, v)
            sku_updated += 1
    db.flush()

    for mdata in parsed["mappings"]:
        vendor = mdata.pop("vendor_stock_nbr")
        sku = db.scalar(select(SkuMaster).where(SkuMaster.vendor_stock_nbr == vendor))
        if not sku:
            continue
        mp = db.scalar(
            select(SkuItemMapping).where(
                SkuItemMapping.market == mdata["market"],
                SkuItemMapping.item_number == mdata["item_number"],
            )
        )
        if mp is None:
            db.add(SkuItemMapping(sku_id=sku.id, **mdata))
        else:
            mp.sku_id = sku.id
            mp.origin_country = mdata["origin_country"]
            mp.is_active_valid = mdata["is_active_valid"]
            mp.replaced_by_item_number = mdata["replaced_by_item_number"]
            if mdata.get("upc"):
                mp.upc = mdata["upc"]
        map_upserted += 1

    snap = UploadSnapshot(
        market="US",
        source_type="WM_QUOTE",
        filename=file.filename or "wm_quote.xlsx",
        schema_variant=", ".join(parsed["sheets_read"]),
        total_rows=len(parsed["skus"]),
        new_rows=sku_created,
        changed_rows=sku_updated,
        summary_json={"sheets_read": parsed["sheets_read"], "mappings_upserted": map_upserted, "pricing_columns_skipped": True},
    )
    db.add(snap)
    db.add(AuditLog(entity_type="MDM", entity_id=snap.filename, action="IMPORT_WM_QUOTE", detail_json=snap.summary_json))
    db.commit()
    return {
        "sheets_read": parsed["sheets_read"],
        "sku_created": sku_created,
        "sku_updated": sku_updated,
        "mappings_upserted": map_upserted,
        "note": "出于商业价格脱敏安全策略，导入过程已自动忽略 FOB / Net FOB / Store cost / 开票价列。",
    }


@router.get("/ports", response_model=list[PortOut])
def list_ports(market: str = "", db: Session = Depends(get_db)):
    stmt = select(PortWarehouse).order_by(PortWarehouse.market, PortWarehouse.port_group, PortWarehouse.po_type)
    if market:
        stmt = stmt.where(PortWarehouse.market == market.upper())
    return db.scalars(stmt).all()


@router.post("/ports", response_model=PortOut)
def create_port(payload: PortIn, db: Session = Depends(get_db)):
    if db.scalar(select(PortWarehouse).where(PortWarehouse.port_code == payload.port_code)):
        raise HTTPException(status_code=409, detail=f"港口编码 {payload.port_code} 已存在")
    row = PortWarehouse(**payload.model_dump())
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.get("/port-pair-rules", response_model=list[PortPairRuleOut])
def list_port_pair_rules(db: Session = Depends(get_db)):
    return db.scalars(select(PortPairRule).order_by(PortPairRule.rule_type, PortPairRule.port_code_a)).all()


@router.post("/port-pair-rules", response_model=PortPairRuleOut)
def create_port_pair_rule(payload: PortPairRuleIn, db: Session = Depends(get_db)):
    row = PortPairRule(**payload.model_dump())
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.patch("/port-pair-rules/{rule_id}", response_model=PortPairRuleOut)
def patch_port_pair_rule(rule_id: int, payload: PortPairRulePatch, db: Session = Depends(get_db)):
    row = db.get(PortPairRule, rule_id)
    if not row:
        raise HTTPException(status_code=404, detail="配对规则不存在")
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(row, k, v)
    db.add(AuditLog(entity_type="PORT_PAIR_RULE", entity_id=f"{row.port_code_a}<->{row.port_code_b}", action="UPDATE", detail_json=payload.model_dump(exclude_unset=True)))
    db.commit()
    db.refresh(row)
    return row


@router.get("/system-rules", response_model=list[SystemRuleOut])
def list_system_rules(db: Session = Depends(get_db)):
    return db.scalars(select(SystemRule).order_by(SystemRule.category, SystemRule.rule_key)).all()


@router.patch("/system-rules/{rule_key}", response_model=SystemRuleOut)
def patch_system_rule(rule_key: str, payload: SystemRulePatch, db: Session = Depends(get_db)):
    row = db.get(SystemRule, rule_key)
    if not row:
        raise HTTPException(status_code=404, detail=f"系统规则 {rule_key} 不存在")
    old_val = row.value_json
    row.value_json = payload.value_json
    sync_pair_rules_from_system_rule(db, rule_key, payload.value_json)
    db.add(AuditLog(entity_type="SYSTEM_RULE", entity_id=rule_key, action="UPDATE", detail_json={"old": old_val, "new": payload.value_json}))
    db.commit()
    db.refresh(row)
    return row
