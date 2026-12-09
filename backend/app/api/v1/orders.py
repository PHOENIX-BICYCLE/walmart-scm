"""Order synchronization (Line_Level_GM 69/38-col & New Order intention sheets), snapshot diff, exceptions, CPV broadcast."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import delete, desc, select
from sqlalchemy.orm import Session, selectinload

from app.config import settings
from app.database import get_db
from app.engines.excel_io import parse_order_workbook
from app.engines.rule_engine import (
    build_cpv_broadcast,
    classify_product,
    evaluate_line_exceptions,
    get_rules_map,
    has_pending_ship_revision,
    is_locked_event_code,
    normalize_factory,
    resolve_port,
)
from app.models.mdm import PortWarehouse, SkuItemMapping, SkuMaster
from app.models.order import PoException, PoLine, PoSnapshotDiff, UploadSnapshot
from app.models.revision import AuditLog
from app.schemas import PoDiffOut, PoExceptionOut, PoExceptionResolve, PoLineOut, PoLinePatch, SnapshotOut
from app.seed import seed_demo_dataset

router = APIRouter()


@router.post("/load-demo")
def load_demo(db: Session = Depends(get_db)):
    stats = seed_demo_dataset(db)
    db.add(AuditLog(entity_type="SYSTEM", entity_id="demo_seed", action="LOAD_DEMO", detail_json=stats))
    db.commit()
    return stats


@router.delete("/reset")
def reset_orders(db: Session = Depends(get_db)):
    """Clear imported PO lines, diffs, exceptions, and order snapshots while preserving MDM and rules."""
    exc_del = db.execute(delete(PoException)).rowcount or 0
    diff_del = db.execute(delete(PoSnapshotDiff)).rowcount or 0
    po_del = db.execute(delete(PoLine)).rowcount or 0
    snap_del = db.execute(delete(UploadSnapshot).where(UploadSnapshot.source_type.in_(["LINE_LEVEL", "NEW_ORDER"]))).rowcount or 0
    db.add(AuditLog(entity_type="SYSTEM", entity_id="orders_reset", action="RESET_ORDERS", detail_json={"po_deleted": po_del, "exceptions_deleted": exc_del}))
    db.commit()
    return {"po_deleted": po_del, "exceptions_deleted": exc_del, "diffs_deleted": diff_del, "snapshots_deleted": snap_del}


@router.post("/upload")
async def upload_orders(
    file: UploadFile = File(...),
    market: str = Form("US"),
    source_type: str = Form("LINE_LEVEL"),  # LINE_LEVEL | NEW_ORDER
    db: Session = Depends(get_db),
):
    mkt = market.upper()
    stype = source_type.upper()
    if mkt not in ("US", "CA"):
        raise HTTPException(status_code=400, detail="market 仅支持 US 或 CA")
    if stype not in ("LINE_LEVEL", "NEW_ORDER"):
        raise HTTPException(status_code=400, detail="source_type 仅支持 LINE_LEVEL 或 NEW_ORDER")

    content = await file.read()
    try:
        schema_variant, records = parse_order_workbook(content, source_type=stype)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"解析 Excel 失败：{exc}") from exc

    settings.ensure_runtime_dirs()
    safe_fname = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}.xlsx"
    stored_path = Path(settings.upload_dir) / safe_fname
    stored_path.write_bytes(content)

    snap = UploadSnapshot(
        market=mkt,
        source_type=stype,
        filename=file.filename or safe_fname,
        stored_path=str(stored_path),
        schema_variant=schema_variant,
        total_rows=len(records),
    )
    db.add(snap)
    db.flush()

    rules = get_rules_map(db)
    ebike_kws = rules.get("ebike_keywords") or []
    locked_codes = rules.get("locked_event_codes") or []
    ports = db.scalars(select(PortWarehouse)).all()
    mappings = {
        (m.market, m.item_number): m for m in db.scalars(select(SkuItemMapping)).all()
    }
    skus_by_id = {s.id: s for s in db.scalars(select(SkuMaster)).all()}
    skus_by_vendor = {s.vendor_stock_nbr.upper(): s for s in skus_by_id.values()}

    new_cnt = 0
    changed_cnt = 0
    exc_cnt = 0
    jump_cnt = 0
    new_ebike_pcs = 0
    new_pedal_pcs = 0
    new_acc_pcs = 0
    has_flow_plan = False
    diffs_preview: list[dict] = []

    intention_prefix = f"INT-{snap.id:04d}"
    for rec in records:
        is_intention = stype == "NEW_ORDER" or not rec["po_nbr"]
        po_nbr = rec["po_nbr"] or (f"{intention_prefix}-R{rec['row_num']}" if stype == "NEW_ORDER" else f"MISSING-PO-{snap.id}-R{rec['row_num']}")
        po_line_nbr = rec["po_line_nbr"] or str(rec["row_num"])

        missing: list[str] = []
        if stype == "LINE_LEVEL":
            if not rec["po_nbr"]:
                missing.append("PO Nbr")
            if rec["po_create_date"] is None:
                missing.append("PO Create Date")
            if not rec["item_number"]:
                missing.append("Item Number")
            if rec["qty"] is None or rec["qty"] <= 0:
                missing.append("Qty")
            if not rec["destination_raw"] and not rec["whse_nbr"]:
                missing.append("Destination")
        else:
            if not rec["item_number"] and not rec["product_desc"]:
                missing.append("Item")
            if not rec["destination_raw"] and not rec["whse_nbr"]:
                missing.append("Destination")

        item_nbr = rec["item_number"]
        mp = mappings.get((mkt, item_nbr)) or mappings.get(("US", item_nbr))
        sku = skus_by_id.get(mp.sku_id) if mp else None
        if sku is None and rec["vendor_stock_nbr"]:
            sku = skus_by_vendor.get(rec["vendor_stock_nbr"].upper())

        cat, fac, default_pol = classify_product(rec["product_desc"], sku, ebike_kws)
        if sku is None and rec["factory_raw"]:
            fac = normalize_factory(rec["factory_raw"], default=fac)
        pol = (rec["loading_port_raw"] or default_pol or ("NINGBO" if fac == "YC" else "SHANGHAI")).upper()
        origin = mp.origin_country if mp else "ID"
        po_type = rec["po_type"] if rec["po_type"] is not None else (23 if mkt == "CA" else 40)

        port_obj = resolve_port(ports, mkt, rec["whse_nbr"], rec["destination_raw"], po_type)
        port_code = port_obj.port_code if port_obj else (rec["whse_nbr"] or rec["destination_raw"] or "UNKNOWN").upper().replace(" ", "_")
        dest_display = port_obj.port_name if port_obj else (rec["destination_raw"] or rec["whse_nbr"] or "")
        qty_val = rec["qty"] if rec["qty"] is not None else 0
        locked = is_locked_event_code(rec["event_code"], locked_codes)
        if rec["event_code"] and "FLOW" in rec["event_code"].upper():
            has_flow_plan = True

        existing = db.scalar(
            select(PoLine).where(PoLine.market == mkt, PoLine.po_nbr == po_nbr, PoLine.po_line_nbr == po_line_nbr)
        )
        ship_jumped = False
        old_ship = None

        if existing is None:
            po = PoLine(
                market=mkt,
                dept_nbr=rec["dept_nbr"],
                po_nbr=po_nbr,
                po_line_nbr=po_line_nbr,
                is_intention_order=is_intention,
                po_type=po_type,
                event_code=rec["event_code"],
                season=rec["season"] or (sku.season if sku else None),
                buyer_name=rec["buyer_name"],
                po_create_date=rec["po_create_date"],
                item_number=item_nbr,
                upc=rec["upc"],
                vendor_stock_nbr=rec["vendor_stock_nbr"] or (sku.vendor_stock_nbr if sku else None),
                product_desc=rec["product_desc"] or (sku.product_desc if sku else ""),
                sku_id=sku.id if sku else None,
                category=cat,
                factory_code=fac,
                loading_port=pol,
                origin_country=origin,
                whse_nbr=rec["whse_nbr"] or (port_obj.whse_nbr if port_obj else None),
                destination_raw=dest_display,
                port_code=port_code,
                vnpk_qty=rec["vnpk_qty"],
                qty_original=qty_val,
                qty_latest=qty_val,
                ship_date_original=rec["ship_date_orig"],
                ship_date_latest=rec["ship_date_latest"],
                instore_date_original=rec["instore_date"],
                cargo_ready_date=rec["cargo_ready_date"],
                status="RECEIVED",
                is_locked=locked,
                last_snapshot_id=snap.id,
            )
            db.add(po)
            db.flush()
            new_cnt += 1
            if cat == "EBIKE":
                new_ebike_pcs += qty_val
            elif cat in ("ACCESSORY", "TRAILER"):
                new_acc_pcs += qty_val
            else:
                new_pedal_pcs += qty_val

            d = PoSnapshotDiff(
                snapshot_id=snap.id,
                po_line_id=po.id,
                po_nbr=po_nbr,
                po_line_nbr=po_line_nbr,
                diff_type="NEW_LINE",
                new_value=f"{qty_val} pcs | {dest_display} | {rec['ship_date_latest'] or 'TBD'}",
                detail=po.product_desc,
            )
            db.add(d)
            diffs_preview.append({"po_nbr": po_nbr, "diff_type": "NEW_LINE", "new_value": d.new_value})
            target_po = po
        else:
            line_changed = False
            if rec["ship_date_latest"] and existing.ship_date_latest and rec["ship_date_latest"] != existing.ship_date_latest:
                old_ship = existing.ship_date_latest
                expected = has_pending_ship_revision(db, existing.po_nbr, existing.item_number, rec["ship_date_latest"])
                existing.ship_date_latest = rec["ship_date_latest"]
                line_changed = True
                if not expected:
                    ship_jumped = True
                    jump_cnt += 1
                d = PoSnapshotDiff(
                    snapshot_id=snap.id,
                    po_line_id=existing.id,
                    po_nbr=po_nbr,
                    po_line_nbr=po_line_nbr,
                    diff_type="SHIP_DATE_JUMP",
                    field_name="ship_date_latest",
                    old_value=old_ship.isoformat(),
                    new_value=rec["ship_date_latest"].isoformat(),
                    is_expected_pending_revision=expected,
                    detail="匹配到待审批 D7/D9 日期修订" if expected else "沃尔玛系统静默跳船期",
                )
                db.add(d)
                diffs_preview.append({"po_nbr": po_nbr, "diff_type": "SHIP_DATE_JUMP", "old_value": d.old_value, "new_value": d.new_value, "expected": expected})

            if rec["qty"] is not None and rec["qty"] != existing.qty_latest:
                old_q = existing.qty_latest
                existing.qty_latest = rec["qty"]
                line_changed = True
                d = PoSnapshotDiff(
                    snapshot_id=snap.id,
                    po_line_id=existing.id,
                    po_nbr=po_nbr,
                    po_line_nbr=po_line_nbr,
                    diff_type="QTY_CHANGED",
                    field_name="qty_latest",
                    old_value=str(old_q),
                    new_value=str(rec["qty"]),
                    detail=f"数量变动 {rec['qty'] - old_q:+d}",
                )
                db.add(d)
                diffs_preview.append({"po_nbr": po_nbr, "diff_type": "QTY_CHANGED", "old_value": str(old_q), "new_value": str(rec["qty"])})

            if dest_display and existing.destination_raw and dest_display != existing.destination_raw and port_code != existing.port_code:
                old_dest = existing.destination_raw
                existing.destination_raw = dest_display
                existing.port_code = port_code
                line_changed = True
                db.add(PoSnapshotDiff(
                    snapshot_id=snap.id,
                    po_line_id=existing.id,
                    po_nbr=po_nbr,
                    po_line_nbr=po_line_nbr,
                    diff_type="DESTINATION_CHANGED",
                    field_name="destination",
                    old_value=old_dest,
                    new_value=dest_display,
                ))

            if line_changed:
                changed_cnt += 1
            existing.last_snapshot_id = snap.id
            if locked:
                existing.is_locked = True
            target_po = existing

        if missing:
            db.add(PoSnapshotDiff(
                snapshot_id=snap.id,
                po_line_id=target_po.id,
                po_nbr=po_nbr,
                po_line_nbr=po_line_nbr,
                diff_type="MISSING_FIELD",
                new_value=", ".join(missing),
                detail="空字段防漏单告警",
            ))

        created_excs = evaluate_line_exceptions(db, target_po, snap.id, sku, mp, missing, ship_jumped, old_ship)
        exc_cnt += len(created_excs)

    snap.new_rows = new_cnt
    snap.changed_rows = changed_cnt
    snap.exception_rows = exc_cnt
    snap.summary_json = {
        "new_ebike_pcs": new_ebike_pcs,
        "new_pedal_pcs": new_pedal_pcs,
        "new_accessory_pcs": new_acc_pcs,
        "ship_date_jumps": jump_cnt,
    }
    snap.cpv_broadcast_text = build_cpv_broadcast(
        market=mkt,
        new_ebike_pcs=new_ebike_pcs,
        new_pedal_pcs=new_pedal_pcs,
        new_accessory_pcs=new_acc_pcs,
        new_lines_count=new_cnt,
        jump_count=jump_cnt,
        exception_count=exc_cnt,
        is_flow_plan=has_flow_plan,
    )
    db.add(AuditLog(
        entity_type="SNAPSHOT",
        entity_id=str(snap.id),
        action=f"UPLOAD_{stype}",
        detail_json={"market": mkt, "filename": snap.filename, "new": new_cnt, "changed": changed_cnt, "exceptions": exc_cnt},
    ))
    db.commit()
    db.refresh(snap)
    return {"snapshot": SnapshotOut.model_validate(snap), "diffs_preview": diffs_preview[:50]}


@router.get("/snapshots", response_model=list[SnapshotOut])
def list_snapshots(db: Session = Depends(get_db)):
    return db.scalars(select(UploadSnapshot).order_by(desc(UploadSnapshot.created_at)).limit(30)).all()


@router.get("/snapshots/{snapshot_id}/diffs", response_model=list[PoDiffOut])
def get_snapshot_diffs(snapshot_id: int, db: Session = Depends(get_db)):
    return db.scalars(select(PoSnapshotDiff).where(PoSnapshotDiff.snapshot_id == snapshot_id).order_by(PoSnapshotDiff.id)).all()


@router.get("", response_model=list[PoLineOut])
def list_orders(
    market: str = "",
    factory_code: str = "",
    po_type: int | None = None,
    status: str = "",
    is_settled: bool | None = None,
    q: str = "",
    db: Session = Depends(get_db),
):
    stmt = select(PoLine).options(selectinload(PoLine.exceptions)).order_by(desc(PoLine.updated_at), PoLine.po_nbr)
    if market:
        stmt = stmt.where(PoLine.market == market.upper())
    if factory_code:
        stmt = stmt.where(PoLine.factory_code == factory_code.upper())
    if po_type is not None:
        stmt = stmt.where(PoLine.po_type == po_type)
    if status:
        stmt = stmt.where(PoLine.status == status.upper())
    if is_settled is not None:
        stmt = stmt.where(PoLine.is_settled == is_settled)

    rows = db.scalars(stmt).all()
    if q:
        ql = q.strip().lower()
        rows = [
            r for r in rows
            if ql in r.po_nbr.lower()
            or ql in r.item_number.lower()
            or ql in r.product_desc.lower()
            or ql in r.destination_raw.lower()
            or (r.event_code and ql in r.event_code.lower())
        ]
    out: list[PoLineOut] = []
    for r in rows:
        item = PoLineOut.model_validate(r)
        item.open_exception_count = sum(1 for e in r.exceptions if e.status == "OPEN")
        out.append(item)
    return out


@router.patch("/{po_line_id}", response_model=PoLineOut)
def patch_order(po_line_id: int, payload: PoLinePatch, db: Session = Depends(get_db)):
    po = db.scalar(select(PoLine).options(selectinload(PoLine.exceptions)).where(PoLine.id == po_line_id))
    if not po:
        raise HTTPException(status_code=404, detail="PO 明细行不存在")
    updates = payload.model_dump(exclude_unset=True)
    for k, v in updates.items():
        setattr(po, k, v)
    db.add(AuditLog(entity_type="PO_LINE", entity_id=f"{po.po_nbr}:{po.po_line_nbr}", action="UPDATE", detail_json={k: str(v) for k, v in updates.items()}))
    db.commit()
    db.refresh(po)
    out = PoLineOut.model_validate(po)
    out.open_exception_count = sum(1 for e in po.exceptions if e.status == "OPEN")
    return out


@router.get("/exceptions", response_model=list[PoExceptionOut])
def list_exceptions(status: str = "", exception_type: str = "", db: Session = Depends(get_db)):
    stmt = select(PoException).order_by(desc(PoException.created_at), PoException.id)
    if status:
        stmt = stmt.where(PoException.status == status.upper())
    if exception_type:
        stmt = stmt.where(PoException.exception_type == exception_type.upper())
    return db.scalars(stmt).all()


@router.patch("/exceptions/{exc_id}", response_model=PoExceptionOut)
def resolve_exception(exc_id: int, payload: PoExceptionResolve, db: Session = Depends(get_db)):
    exc = db.get(PoException, exc_id)
    if not exc:
        raise HTTPException(status_code=404, detail="异常工单不存在")
    exc.status = payload.status
    exc.resolution_note = payload.resolution_note
    exc.resolved_at = datetime.now() if payload.status == "RESOLVED" else None
    if exc.po_line_id:
        po = db.get(PoLine, exc.po_line_id)
        if po and payload.unblock_dispatch:
            po.dispatch_blocked = False
        if po and payload.status == "RESOLVED":
            still_open = db.scalar(
                select(PoException.id).where(PoException.po_line_id == po.id, PoException.id != exc.id, PoException.status == "OPEN").limit(1)
            )
            if still_open is None and po.status == "EXCEPTION":
                po.status = "RECEIVED"
            if still_open is None:
                po.dispatch_blocked = False
    db.add(AuditLog(entity_type="PO_EXCEPTION", entity_id=str(exc.id), action=f"SET_{payload.status}", detail_json={"note": payload.resolution_note}))
    db.commit()
    db.refresh(exc)
    return exc
