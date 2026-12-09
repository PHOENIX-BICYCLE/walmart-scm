"""Configurable rule engine: aliases, port mapping, classification, 5 exception detectors, CPV broadcast."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.constants import (
    DEFAULT_ACCESSORY_KEYWORDS,
    DEFAULT_EBIKE_KEYWORDS,
    DEFAULT_LOCKED_EVENT_CODES,
    DEFAULT_SYSTEM_RULES,
    FACTORY_ALIASES,
)
from app.models.mdm import PortPairRule, PortWarehouse, SkuItemMapping, SkuMaster, SystemRule
from app.models.order import PoException, PoLine
from app.models.revision import RevisionBatch, RevisionItem


def get_rules_map(db: Session) -> dict[str, Any]:
    rules = {r["rule_key"]: r["value_json"] for r in DEFAULT_SYSTEM_RULES}
    for row in db.scalars(select(SystemRule)).all():
        rules[row.rule_key] = row.value_json
    return rules


def sync_pair_rules_from_system_rule(db: Session, rule_key: str, value: Any) -> None:
    """Keep port_pair_rule aligned when top-level SOP conflict switches are updated."""
    if rule_key == "df_allow_same_port_40_43":
        pairs = db.scalars(select(PortPairRule).where(PortPairRule.rule_type == "SAME_PORT_40_43")).all()
        for pair in pairs:
            pair.allow_pedal = bool(value)
    elif rule_key == "yc_midwest_elwood_require_approval":
        pairs = db.scalars(select(PortPairRule).where(PortPairRule.rule_type == "SPECIAL_CROSS_TYPE")).all()
        for pair in pairs:
            pair.need_mini_approval = bool(value)


def normalize_factory(raw: str | None, default: str = "DF") -> str:
    if not raw:
        return default
    cleaned = str(raw).strip().upper()
    for alias, code in FACTORY_ALIASES.items():
        al = alias.upper()
        if al.isascii():
            # Prevent substring false positives like 'YC' matching inside 'BICYCLE'
            if re.search(rf"(?<![A-Z]){re.escape(al)}(?![A-Z])", cleaned):
                return code
        elif al in cleaned:
            return code
    return default


def resolve_port(
    db_ports: list[PortWarehouse],
    market: str,
    whse_nbr: str | None,
    destination_raw: str | None,
    po_type: int | None,
) -> PortWarehouse | None:
    mkt = (market or "US").upper()
    candidates = [p for p in db_ports if p.market == mkt] or db_ports
    whse_clean = str(whse_nbr or "").strip().lstrip("0")
    if whse_clean:
        for p in candidates:
            if p.whse_nbr.lstrip("0") == whse_clean:
                return p
    dest_norm = " ".join(str(destination_raw or "").upper().replace("-", " ").split())
    if dest_norm:
        for p in candidates:
            names = [p.port_name, p.port_code, *(p.aliases or [])]
            for name in names:
                n_norm = " ".join(str(name).upper().replace("-", " ").split())
                if n_norm and (dest_norm == n_norm or n_norm in dest_norm or dest_norm in n_norm):
                    return p
        # Fallback match by port group + PO type when destination drops STORAGE/FLOW suffix
        for p in candidates:
            if p.port_group.upper() in dest_norm and (po_type is None or p.po_type == po_type):
                return p
    return None


def classify_product(
    product_desc: str,
    sku: SkuMaster | None,
    ebike_keywords: list[str] | None = None,
) -> tuple[str, str, str]:
    """Return (category, factory_code, default_loading_port)."""
    if sku is not None:
        return sku.category, sku.factory_code, sku.default_loading_port
    desc_up = (product_desc or "").upper()
    for kw in DEFAULT_ACCESSORY_KEYWORDS:
        if kw in desc_up:
            return "ACCESSORY", "DF", "SHANGHAI"
    for kw in (ebike_keywords or DEFAULT_EBIKE_KEYWORDS):
        if kw.upper() in desc_up:
            return "EBIKE", "YC", "NINGBO"
    return "PEDAL", "DF", "SHANGHAI"


def is_locked_event_code(event_code: str | None, locked_prefixes: list[str] | None = None) -> bool:
    if not event_code:
        return False
    ev_up = str(event_code).strip().upper()
    return any(ev_up.startswith(prefix.upper()) for prefix in (locked_prefixes or DEFAULT_LOCKED_EVENT_CODES))


def has_pending_ship_revision(db: Session, po_nbr: str, item_number: str, target_date: date | None) -> bool:
    """Distinguish Walmart random ship-date jumps from in-flight D7/D9 date revisions."""
    stmt = (
        select(RevisionItem)
        .join(RevisionBatch, RevisionBatch.id == RevisionItem.batch_id)
        .where(
            RevisionItem.po_nbr == po_nbr,
            RevisionItem.item_number == item_number,
            RevisionItem.revised_field.in_(["Supplier Ship Date", "In Store Date"]),
            RevisionBatch.revlog_stage_status != "REVLOG_APPROVED",
            RevisionBatch.email_stage_status != "REJECTED",
        )
    )
    rows = db.scalars(stmt).all()
    if not rows:
        return False
    if target_date is None:
        return True
    target_iso = target_date.isoformat()
    return any(target_iso in str(r.new_value) for r in rows)


def evaluate_line_exceptions(
    db: Session,
    po_line: PoLine,
    snapshot_id: int | None,
    sku: SkuMaster | None,
    mapping: SkuItemMapping | None,
    missing_fields: list[str],
    ship_date_jumped: bool,
    old_ship_date: date | None,
) -> list[PoException]:
    """Run all 5 high-risk anomaly detectors from SOP v2.2 & 2026-12-02 meeting notes."""
    created: list[PoException] = []

    def _add(
        exc_type: str,
        severity: str,
        allow_fcl: bool,
        block_dispatch: bool,
        action: str,
        payload: dict[str, Any],
    ) -> None:
        # Avoid duplicate identical OPEN alerts for the same PO line & type
        existing = db.scalar(
            select(PoException).where(
                PoException.po_line_id == po_line.id,
                PoException.exception_type == exc_type,
                PoException.status == "OPEN",
            )
        )
        if existing:
            existing.payload_json = payload
            existing.suggested_action = action
            existing.snapshot_id = snapshot_id
            return
        exc = PoException(
            po_line_id=po_line.id,
            snapshot_id=snapshot_id,
            po_nbr=po_line.po_nbr,
            item_number=po_line.item_number,
            exception_type=exc_type,
            severity=severity,
            status="OPEN",
            allow_fcl_planning=allow_fcl,
            block_factory_dispatch=block_dispatch,
            suggested_action=action,
            payload_json=payload,
        )
        db.add(exc)
        created.append(exc)

    # 1. Missing required fields (prevents silent Excel filter omission)
    if missing_fields:
        _add(
            "MISSING_REQUIRED_FIELD",
            "HIGH",
            allow_fcl=False,
            block_dispatch=True,
            action=f"导出的沃尔玛订单存在空字段（{', '.join(missing_fields)}），请核对原始 Supplier One 页面防漏单后再排柜。",
            payload={"missing_fields": missing_fields},
        )
    elif po_line.item_number not in ("0", "000000", ""):
        stale_missing = db.scalars(
            select(PoException).where(
                PoException.po_line_id == po_line.id,
                PoException.exception_type == "MISSING_REQUIRED_FIELD",
                PoException.status == "OPEN",
            )
        ).all()
        for sm in stale_missing:
            sm.status = "RESOLVED"
            sm.resolution_note = "重新导入后缺失字段已补齐，系统自动消除"
            sm.resolved_at = datetime.now()

    # 2. Unexpected Ship Date jump
    if ship_date_jumped:
        _add(
            "SHIP_DATE_JUMP",
            "HIGH",
            allow_fcl=True,
            block_dispatch=False,
            action=(
                f"船期由 {old_ship_date} 静默跳变为 {po_line.ship_date_latest}，且无匹配中的 D7/D9 修订申请。"
                "请确认是否需同步工厂、验货机构或提报 D7/D9 改回。"
            ),
            payload={
                "old_ship_date": old_ship_date.isoformat() if old_ship_date else None,
                "new_ship_date": po_line.ship_date_latest.isoformat() if po_line.ship_date_latest else None,
            },
        )

    # 3. Origin country Item Number mismatch (e.g. legacy CN Item issued instead of ID Indonesia)
    # Per Flowchart 2 & SOP v2.2 §8.1: BLOCK factory dispatch, ALLOW FCL planning.
    if mapping is not None and not mapping.is_active_valid:
        replacement = mapping.replaced_by_item_number or "待确认新 Item 号"
        _add(
            "ORIGIN_ITEM_MISMATCH",
            "CRITICAL",
            allow_fcl=True,
            block_dispatch=True,
            action=(
                f"命中已停用/旧产地 Item 号（原产地 {mapping.origin_country}，应替换为 {replacement}）。"
                "已阻断下发要货单；按流程图 2 可继续纳入算柜，同时请在 D7/D9 中心一键生成取消重下申请邮件发给 Mini。"
            ),
            payload={
                "wrong_item_number": po_line.item_number,
                "origin_country": mapping.origin_country,
                "replaced_by_item_number": mapping.replaced_by_item_number,
            },
        )
        po_line.dispatch_blocked = True

    # 4. Omni / Store vs Dotcom channel mismatch (US PO Type 40 vs 43)
    if sku is not None and po_line.market == "US":
        ch = (sku.channel_attr or "OMNI").upper()
        if ch == "STORE" and po_line.po_type == 43:
            _add(
                "CHANNEL_MISMATCH",
                "MEDIUM",
                allow_fcl=True,
                block_dispatch=False,
                action="主数据渠道属性为纯线下 STORE，但落单为 PO Type 43（Flow/线上），请与买手确认是否误下单。",
                payload={"sku_channel": ch, "po_type": po_line.po_type},
            )
        elif ch == "DOTCOM" and po_line.po_type == 40:
            _add(
                "CHANNEL_MISMATCH",
                "MEDIUM",
                allow_fcl=True,
                block_dispatch=False,
                action="主数据渠道属性为纯线上 DOTCOM，但落单为 PO Type 40（Storage/线下），请核实渠道归属。",
                payload={"sku_channel": ch, "po_type": po_line.po_type},
            )

    # 5. New item premature reorder (before any initial PO for the same SKU is shipped)
    if sku is not None and sku.is_new_item and not po_line.is_intention_order:
        ev = (po_line.event_code or "").upper()
        is_replen = any(tag in ev for tag in ("POSREP", "POSRFP", "OLREP", "REPLEN", "RPWAV"))
        if is_replen:
            shipped_exists = db.scalar(
                select(PoLine.id).where(
                    PoLine.sku_id == sku.id,
                    PoLine.status == "SHIPPED",
                ).limit(1)
            )
            if shipped_exists is None:
                _add(
                    "NEW_ITEM_PREMATURE_REORDER",
                    "HIGH",
                    allow_fcl=True,
                    block_dispatch=True,
                    action=f"新品（{sku.season}）尚无已出运（SHIPPED）的首批 PO，但系统已下发返单事件 {po_line.event_code}，疑似虚假返单，请人工与买手复核。",
                    payload={"season": sku.season, "event_code": po_line.event_code},
                )
                po_line.dispatch_blocked = True

    # Handle CA temporary placeholder Item = 0 warning cleanly
    if po_line.item_number in ("0", "000000", ""):
        _add(
            "MISSING_REQUIRED_FIELD",
            "MEDIUM",
            allow_fcl=True,
            block_dispatch=True,
            action=f"Item Number 为临时占位符（'{po_line.item_number}'，UPC: {po_line.upc or '无'}），可用于 Flow Plan 算柜预排，正式下厂前须补齐沃尔玛 Item 号。",
            payload={"missing_fields": ["item_number_placeholder"], "upc": po_line.upc},
        )

    db.flush()
    if created and po_line.status == "RECEIVED":
        po_line.status = "EXCEPTION"
    elif not created and po_line.status == "EXCEPTION":
        still_open = db.scalar(
            select(PoException.id).where(PoException.po_line_id == po_line.id, PoException.status == "OPEN").limit(1)
        )
        if still_open is None:
            po_line.status = "RECEIVED"
            po_line.dispatch_blocked = False
    return created


def build_cpv_broadcast(
    market: str,
    new_ebike_pcs: int,
    new_pedal_pcs: int,
    new_accessory_pcs: int,
    new_lines_count: int,
    jump_count: int,
    exception_count: int,
    is_flow_plan: bool = False,
    query_date: date | None = None,
) -> str:
    """Format daily/tri-weekly group broadcast matching CPV SOP v1.0."""
    d = query_date or datetime.now().date()
    site = "美国" if market.upper() == "US" else "加拿大"
    date_tag = f"{d.month}/{d.day}"
    total = new_ebike_pcs + new_pedal_pcs + new_accessory_pcs
    if new_lines_count == 0 and jump_count == 0:
        return f"{date_tag} {site}CPV查询 今日无新增"

    lines = []
    if new_lines_count > 0:
        label = "新增FLOW PLAN订单" if is_flow_plan else f"新增订单（{new_lines_count} 行）"
        lines.append(f"{date_tag} {site}CPV查询 {label}")
        lines.append(f"锂电车 {new_ebike_pcs:,} PCS")
        lines.append(f"自行车 {new_pedal_pcs:,} PCS")
        if new_accessory_pcs > 0:
            lines.append(f"配件/拖车 {new_accessory_pcs:,} PCS")
        lines.append(f"合计 {total:,} PCS")
    else:
        lines.append(f"{date_tag} {site}CPV查询 今日无新增PO行")

    if jump_count > 0:
        lines.append(f"⚠ 检测到跳船期变更：{jump_count} 行（请登录系统 Diff 核对）")
    if exception_count > 0:
        lines.append(f"⚠ 触发异常拦截：{exception_count} 条（含产地Item/空字段/渠道校验）")
    return "\n".join(lines)
