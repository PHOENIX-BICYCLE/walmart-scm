"""D7 (US) / D9 (CA) PO Revisions API with dual-state approval workflow, dropdown dictionary, Excel export & sanitized email."""

from __future__ import annotations

from datetime import datetime
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import desc, select
from sqlalchemy.orm import Session, selectinload

from app.constants import REVISED_FIELDS, REVISION_REASONS, RVSN_COMMENT_TEXTS
from app.database import get_db
from app.engines.ai_gateway import polish_email_with_optional_llm
from app.engines.excel_io import export_revision_workbook, parse_int
from app.engines.revision_engine import (
    build_cancel_items_from_origin_exceptions,
    build_revision_items_from_plan,
    draft_buyer_email,
)
from app.models.container import ContainerPlan, ContainerUnit
from app.models.order import PoException, PoLine
from app.models.revision import AuditLog, RevisionBatch, RevisionItem
from app.schemas import (
    AuditLogOut,
    CreateRevisionFromExceptionsRequest,
    CreateRevisionFromPlanRequest,
    RevisionBatchOut,
    RevisionItemPatch,
    RevisionStageTransition,
)

router = APIRouter()


@router.get("/dropdowns")
def get_dropdown_options():
    return {
        "revised_fields": REVISED_FIELDS,
        "revision_reasons": REVISION_REASONS,
        "rvsn_comment_texts": RVSN_COMMENT_TEXTS,
    }


@router.get("", response_model=list[RevisionBatchOut])
def list_revisions(db: Session = Depends(get_db)):
    stmt = select(RevisionBatch).options(selectinload(RevisionBatch.items)).order_by(desc(RevisionBatch.created_at))
    return db.scalars(stmt).all()


@router.post("/from-plan", response_model=RevisionBatchOut)
def create_from_plan(payload: CreateRevisionFromPlanRequest, db: Session = Depends(get_db)):
    plan = db.scalar(
        select(ContainerPlan)
        .options(selectinload(ContainerPlan.batch), selectinload(ContainerPlan.units).selectinload(ContainerUnit.items))
        .where(ContainerPlan.id == payload.plan_id)
    )
    if not plan or not plan.batch:
        raise HTTPException(status_code=404, detail="算柜方案不存在")

    market = plan.batch.market
    form_type = "D9" if market == "CA" else "D7"
    code = f"{form_type}-{market}-{datetime.now().strftime('%m%d%H%M')}-{uuid4().hex[:3].upper()}"
    batch = RevisionBatch(
        batch_code=code,
        title=payload.title or f"{plan.batch.batch_code} 拼柜修订申请 ({plan.strategy_label})",
        market=market,
        form_type=form_type,
        container_batch_id=plan.batch.id,
        email_reviewer=payload.email_reviewer,
        revlog_reviewer=payload.revlog_reviewer,
    )
    db.add(batch)
    db.flush()

    po_ids = [it.po_line_id for u in plan.units for it in u.items if it.po_line_id]
    po_lookup = {p.id: p for p in db.scalars(select(PoLine).where(PoLine.id.in_(po_ids))).all()} if po_ids else {}
    items = build_revision_items_from_plan(batch, plan, po_lookup)
    if not items:
        db.rollback()
        raise HTTPException(status_code=400, detail="当前方案与原 PO 数量/船期完全一致，无需生成 D7/D9 修订申请。")
    for it in items:
        db.add(it)
    db.flush()
    db.refresh(batch, ["items"])

    subj, body = draft_buyer_email(batch, follow_up=False)
    batch.email_draft_subject = subj
    batch.email_draft_body = body
    db.add(AuditLog(entity_type="REVISION_BATCH", entity_id=code, action="CREATE_FROM_PLAN", detail_json={"plan_id": plan.id, "lines": len(items)}))
    db.commit()
    return db.scalar(select(RevisionBatch).options(selectinload(RevisionBatch.items)).where(RevisionBatch.id == batch.id))


@router.post("/from-origin-exceptions", response_model=RevisionBatchOut)
def create_from_origin_exceptions(payload: CreateRevisionFromExceptionsRequest, db: Session = Depends(get_db)):
    excs = db.scalars(
        select(PoException).where(PoException.id.in_(payload.exception_ids), PoException.exception_type == "ORIGIN_ITEM_MISMATCH")
    ).all()
    pairs: list[tuple[PoException, PoLine]] = []
    for e in excs:
        if e.po_line_id:
            po = db.get(PoLine, e.po_line_id)
            if po:
                pairs.append((e, po))
    if not pairs:
        raise HTTPException(status_code=400, detail="未找到有效的产地 Item 错配异常工单。")

    mkt = payload.market.upper()
    form_type = "D9" if mkt == "CA" else "D7"
    code = f"{form_type}-COO-{datetime.now().strftime('%m%d%H%M')}-{uuid4().hex[:3].upper()}"
    batch = RevisionBatch(batch_code=code, title=payload.title, market=mkt, form_type=form_type)
    db.add(batch)
    db.flush()
    for it in build_cancel_items_from_origin_exceptions(batch, pairs):
        db.add(it)
    db.flush()
    db.refresh(batch, ["items"])
    subj, body = draft_buyer_email(batch, follow_up=False)
    batch.email_draft_subject = subj
    batch.email_draft_body = body
    db.add(AuditLog(entity_type="REVISION_BATCH", entity_id=code, action="CREATE_FROM_ORIGIN_EXCEPTIONS", detail_json={"lines": len(pairs)}))
    db.commit()
    return db.scalar(select(RevisionBatch).options(selectinload(RevisionBatch.items)).where(RevisionBatch.id == batch.id))


@router.patch("/items/{item_id}", response_model=RevisionBatchOut)
def patch_revision_item(item_id: int, payload: RevisionItemPatch, db: Session = Depends(get_db)):
    it = db.get(RevisionItem, item_id)
    if not it:
        raise HTTPException(status_code=404, detail="修订行不存在")
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(it, k, v)
    if it.revised_field == "Total Cartons Per Line":
        nv = parse_int(it.new_value)
        it.qty_delta = (nv - it.po_qty_carton) if nv is not None else None
    elif it.revised_field == "PO Cancel":
        it.qty_delta = -it.po_qty_carton
    else:
        it.qty_delta = None
    db.commit()
    return db.scalar(select(RevisionBatch).options(selectinload(RevisionBatch.items)).where(RevisionBatch.id == it.batch_id))


@router.post("/{batch_id}/transition", response_model=RevisionBatchOut)
def transition_stage(batch_id: int, payload: RevisionStageTransition, db: Session = Depends(get_db)):
    batch = db.scalar(select(RevisionBatch).options(selectinload(RevisionBatch.items)).where(RevisionBatch.id == batch_id))
    if not batch:
        raise HTTPException(status_code=404, detail="修订批次不存在")
    now = datetime.now()
    act = payload.action

    if act == "SEND_EMAIL":
        batch.email_stage_status = "EMAIL_SENT"
        batch.email_sent_at = now
        _update_linked_po_status(db, batch, "D7_PENDING")
    elif act == "BUYER_APPROVE":
        batch.email_stage_status = "BUYER_APPROVED"
        batch.email_approved_at = now
        if batch.revlog_stage_status == "NOT_STARTED":
            _update_linked_po_status(db, batch, "REVLOG_PENDING")
    elif act == "BUYER_REJECT":
        batch.email_stage_status = "REJECTED"
        _update_linked_po_status(db, batch, "PLANNING")
    elif act == "SUBMIT_REVLOG":
        if batch.email_stage_status != "BUYER_APPROVED":
            raise HTTPException(status_code=400, detail="请先完成阶段一「D7/D9 邮件审批通过」，再标记提交 Retail Link Revision Log。")
        batch.revlog_stage_status = "REVLOG_SUBMITTED"
        batch.revlog_submitted_at = now
        _update_linked_po_status(db, batch, "REVLOG_PENDING")
    elif act == "REVLOG_APPROVE":
        if batch.revlog_stage_status != "REVLOG_SUBMITTED":
            raise HTTPException(status_code=400, detail="请先标记「已提交 Revision Log」，再执行终审通过。")
        batch.revlog_stage_status = "REVLOG_APPROVED"
        batch.revlog_approved_at = now
        for it in batch.items:
            if not it.po_line_id:
                continue
            po = db.get(PoLine, it.po_line_id)
            if not po:
                continue
            if it.revised_field == "PO Cancel":
                po.status = "CANCELLED"
            elif it.revised_field == "Total Cartons Per Line":
                nv = parse_int(it.new_value)
                if nv is not None:
                    po.qty_approved = nv
                    po.qty_latest = nv
                po.status = "ORDERED"
            else:
                po.status = "ORDERED"
    elif act == "REOPEN":
        batch.email_stage_status = "DRAFT"
        batch.revlog_stage_status = "NOT_STARTED"

    if payload.note:
        batch.notes = payload.note
    db.add(AuditLog(entity_type="REVISION_BATCH", entity_id=batch.batch_code, action=act, detail_json={"note": payload.note}))
    db.commit()
    return db.scalar(select(RevisionBatch).options(selectinload(RevisionBatch.items)).where(RevisionBatch.id == batch_id))


def _update_linked_po_status(db: Session, batch: RevisionBatch, status: str) -> None:
    for it in batch.items:
        if it.po_line_id:
            po = db.get(PoLine, it.po_line_id)
            if po and po.status != "CANCELLED":
                po.status = status


@router.post("/{batch_id}/draft-email")
def regenerate_email(batch_id: int, follow_up: bool = False, use_llm: bool = False, db: Session = Depends(get_db)):
    batch = db.scalar(select(RevisionBatch).options(selectinload(RevisionBatch.items)).where(RevisionBatch.id == batch_id))
    if not batch:
        raise HTTPException(status_code=404, detail="修订批次不存在")
    subj, body = draft_buyer_email(batch, follow_up=follow_up)
    engine_used = "template_deterministic"
    if use_llm:
        subj, body, engine_used = polish_email_with_optional_llm(subj, body)
    batch.email_draft_subject = subj
    batch.email_draft_body = body
    db.commit()
    return {"subject": subj, "body": body, "engine": engine_used}


@router.get("/{batch_id}/export-xlsx")
def export_revision_xlsx(batch_id: int, db: Session = Depends(get_db)):
    batch = db.scalar(select(RevisionBatch).options(selectinload(RevisionBatch.items)).where(RevisionBatch.id == batch_id))
    if not batch:
        raise HTTPException(status_code=404, detail="修订批次不存在")
    data = export_revision_workbook(batch)
    fname = f"{batch.batch_code}_{batch.form_type}_PO_Revisions.xlsx"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


@router.get("/audit-logs", response_model=list[AuditLogOut])
def list_audit_logs(limit: int = 80, db: Session = Depends(get_db)):
    return db.scalars(select(AuditLog).order_by(desc(AuditLog.created_at)).limit(min(limit, 200))).all()
