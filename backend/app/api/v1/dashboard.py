"""Operational KPI dashboard and 7-rule SLA watchlist."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.engines.rule_engine import get_rules_map
from app.models.container import ContainerBatch
from app.models.mdm import PortWarehouse, SkuMaster
from app.models.order import PoException, PoLine, UploadSnapshot
from app.models.revision import AuditLog, RevisionBatch

router = APIRouter()


@router.get("/summary")
def get_dashboard_summary(db: Session = Depends(get_db)):
    rules = get_rules_map(db)
    sla_cfg = rules.get("sla_thresholds", {})
    now = datetime.now()
    today = date.today()

    pos = db.scalars(select(PoLine).where(PoLine.status != "CANCELLED")).all()
    open_excs = db.scalars(select(PoException).where(PoException.status == "OPEN")).all()
    batches = db.scalars(select(ContainerBatch).order_by(desc(ContainerBatch.created_at))).all()
    revisions = db.scalars(select(RevisionBatch).order_by(desc(RevisionBatch.created_at))).all()
    snapshots = db.scalars(select(UploadSnapshot).order_by(desc(UploadSnapshot.created_at)).limit(5)).all()
    recent_logs = db.scalars(select(AuditLog).order_by(desc(AuditLog.created_at)).limit(10)).all()
    sku_count = len(db.scalars(select(SkuMaster.id)).all())
    port_count = len(db.scalars(select(PortWarehouse.id)).all())

    by_status = Counter(p.status for p in pos)
    by_factory = Counter()
    by_port = Counter()
    unsettled_lines = 0
    for p in pos:
        by_factory[p.factory_code] += p.qty_latest
        by_port[p.destination_raw or p.port_code or "未映射"] += p.qty_latest
        if not p.is_settled and p.status in ("RECEIVED", "EXCEPTION", "PLANNING"):
            unsettled_lines += 1

    exc_by_type = Counter(e.exception_type for e in open_excs)
    pending_email_revs = sum(1 for r in revisions if r.email_stage_status == "EMAIL_SENT")
    pending_revlog_revs = sum(
        1 for r in revisions if r.email_stage_status == "BUYER_APPROVED" and r.revlog_stage_status in ("NOT_STARTED", "REVLOG_SUBMITTED")
    )

    # SLA watchlist grounded in Business Manual Chapter 11
    sla_alerts: list[dict] = []
    lead_reg = int(sla_cfg.get("order_lead_regular_days", 60))
    lead_new = int(sla_cfg.get("order_lead_new_season_days", 90))
    crd_margin = int(sla_cfg.get("cargo_ready_before_ship_days", 7))
    for p in pos:
        if p.status in ("SHIPPED", "ORDERED"):
            continue
        if p.ship_date_latest:
            days_left = (p.ship_date_latest - today).days
            is_new_season = bool(p.season and any(s in p.season.upper() for s in ("SS26", "SS27")))
            threshold = lead_new if is_new_season else lead_reg
            if days_left <= threshold:
                sla_alerts.append({
                    "level": "CRITICAL" if days_left <= 30 else "WARNING",
                    "category": "下单交期红线",
                    "ref": f"{p.po_nbr} / {p.item_number}",
                    "message": f"{p.season or '常规'}款距 Ship Date（{p.ship_date_latest}）仅剩 {days_left} 天（阈值 ≤ {threshold} 天），当前状态 {p.status}",
                })
            if p.cargo_ready_date and p.cargo_ready_date > p.ship_date_latest - timedelta(days=crd_margin):
                sla_alerts.append({
                    "level": "CRITICAL",
                    "category": "工厂货好红线",
                    "ref": f"{p.po_nbr} / {p.item_number}",
                    "message": f"CRD（{p.cargo_ready_date}）晚于 Ship Date - {crd_margin} 天，请触发延期排查或 D7",
                })

    fac_days = int(sla_cfg.get("factory_calc_days", 2))
    for b in batches:
        if b.status == "SENT_TO_FACTORY" and b.updated_at and (now - b.updated_at).days >= fac_days:
            sla_alerts.append({
                "level": "CRITICAL",
                "category": "算柜回表超时",
                "ref": b.batch_code,
                "message": f"发往 {b.factory_code} 工厂已超过 {fac_days} 天未回传确认表",
            })

    d7_days = int(sla_cfg.get("d7_approval_days", 2))
    rl_days = int(sla_cfg.get("revlog_submit_days", 1))
    for r in revisions:
        if r.email_stage_status == "EMAIL_SENT" and r.email_sent_at and (now - r.email_sent_at).days >= d7_days:
            sla_alerts.append({
                "level": "WARNING",
                "category": "D7/D9 邮件审批超时",
                "ref": r.batch_code,
                "message": f"已发 {r.email_reviewer} 超过 {d7_days} 天未反馈，建议发送 Follow-up 邮件",
            })
        if r.email_stage_status == "BUYER_APPROVED" and r.revlog_stage_status == "NOT_STARTED":
            elapsed = (now - r.email_approved_at).days if r.email_approved_at else 0
            sla_alerts.append({
                "level": "CRITICAL" if elapsed >= rl_days else "WARNING",
                "category": "漏提 Revision Log 提醒",
                "ref": r.batch_code,
                "message": f"买手已批准邮件，但尚未提交 Retail Link Revision Log（终审：{r.revlog_reviewer}）",
            })

    return {
        "kpis": {
            "open_po_lines": len(pos),
            "total_units": sum(p.qty_latest for p in pos),
            "unsettled_lines": unsettled_lines,
            "open_exceptions": len(open_excs),
            "critical_exceptions": sum(1 for e in open_excs if e.severity == "CRITICAL"),
            "container_batches": len(batches),
            "pending_email_revisions": pending_email_revs,
            "pending_revlog_revisions": pending_revlog_revs,
            "sku_count": sku_count,
            "port_count": port_count,
        },
        "charts": {
            "by_status": [{"name": k, "value": v} for k, v in by_status.items()],
            "by_factory": [{"name": "悦驰 YC (锂电)" if k == "YC" else "丹凤 DF (自行车/配件)", "code": k, "value": v} for k, v in by_factory.items()],
            "top_ports": [{"name": k, "value": v} for k, v in by_port.most_common(8)],
            "exceptions_by_type": [{"name": k, "value": v} for k, v in exc_by_type.items()],
        },
        "sop_defaults": {
            "df_allow_same_port_40_43": rules.get("df_allow_same_port_40_43", False),
            "yc_midwest_elwood_require_approval": rules.get("yc_midwest_elwood_require_approval", True),
            "maap_flow_offset_days": rules.get("maap_flow_offset_days", 3),
            "default_capacity_mode": rules.get("default_capacity_mode", "STD_LOAD_RATIO"),
        },
        "sla_alerts": sla_alerts[:25],
        "sla_total": len(sla_alerts),
        "recent_snapshots": [
            {
                "id": s.id,
                "market": s.market,
                "source_type": s.source_type,
                "filename": s.filename,
                "schema_variant": s.schema_variant,
                "total_rows": s.total_rows,
                "new_rows": s.new_rows,
                "changed_rows": s.changed_rows,
                "exception_rows": s.exception_rows,
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
            for s in snapshots
        ],
        "recent_audit_logs": [
            {
                "id": log.id,
                "entity_type": log.entity_type,
                "entity_id": log.entity_id,
                "action": log.action,
                "detail_json": log.detail_json,
                "created_at": log.created_at.isoformat() if log.created_at else None,
            }
            for log in recent_logs
        ],
    }
