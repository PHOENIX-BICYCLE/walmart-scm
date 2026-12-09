"""D7/D9 revision item drafting, sanitized buyer emails, and factory color-sticker liaison letter."""

from __future__ import annotations

from datetime import date

from app.constants import SUPPLIER_NAME_DEFAULT
from app.engines.ai_gateway import sanitize_text
from app.models.container import ContainerBatch, ContainerPlan
from app.models.order import PoException, PoLine
from app.models.revision import RevisionBatch, RevisionItem


def build_revision_items_from_plan(
    batch: RevisionBatch,
    plan: ContainerPlan,
    po_lookup: dict[int, PoLine],
    buyer_fallback: str = "ANDREW HOYT (AHOYT01)",
) -> list[RevisionItem]:
    items: list[RevisionItem] = []
    # Aggregate suggested/confirmed qty per PO line so multi-container split POs submit total line qty
    grouped: dict[tuple[Optional_int, str, str], dict] = {}
    for unit in plan.units:
        for alloc in unit.items:
            key = (alloc.po_line_id, alloc.po_nbr, alloc.item_number)
            qty = alloc.factory_confirmed_qty if alloc.factory_confirmed_qty is not None else alloc.sh_suggested_qty
            po = po_lookup.get(alloc.po_line_id) if alloc.po_line_id else None
            entry = grouped.setdefault(key, {
                "alloc": alloc,
                "unit": unit,
                "po": po,
                "new_qty": 0,
                "orig_qty": po.qty_latest if po else alloc.orig_qty,
                "split": False,
                "approval": False,
            })
            entry["new_qty"] += qty
            if alloc.needs_po_split or unit.needs_po_split:
                entry["split"] = True
            if unit.requires_mini_approval:
                entry["approval"] = True

    today = date.today()
    for entry in grouped.values():
        alloc = entry["alloc"]
        unit = entry["unit"]
        po: PoLine | None = entry["po"]
        orig_qty = entry["orig_qty"]
        new_qty = entry["new_qty"]
        buyer = (po.buyer_name if po and po.buyer_name else buyer_fallback)
        remark_parts = []
        if entry["approval"]:
            remark_parts.append("Cross-port pairing requires Mini approval")
        if entry["split"]:
            remark_parts.append("Multi-container PO; confirm split PO if required")
        remark = "; ".join(remark_parts)

        if new_qty != orig_qty:
            items.append(RevisionItem(
                batch_id=batch.id,
                po_line_id=alloc.po_line_id,
                supplier_name=SUPPLIER_NAME_DEFAULT,
                buyer_name=buyer,
                po_nbr=alloc.po_nbr,
                po_type=alloc.po_type,
                event_code=alloc.event_code or "",
                po_qty_carton=orig_qty,
                po_ship_date=po.ship_date_latest if po else alloc.planned_ship_date,
                instore_date=po.instore_date_original if po else alloc.planned_instore_date,
                item_number=alloc.item_number,
                item_description=alloc.product_desc,
                loading_port=unit.loading_port,
                destination=alloc.destination,
                revised_field="Total Cartons Per Line",
                new_value=str(new_qty),
                qty_delta=new_qty - orig_qty,
                revision_reason="Supplier - Other",
                rvsn_comment_text="37.Supplier requested - Fulfill FCL",
                request_submit_date=today,
                supplier_remark=remark,
            ))

        # Date revision rule: PO Type 40 -> Supplier Ship Date; PO Type 43 -> In Store Date
        orig_ship = po.ship_date_latest if po else None
        if alloc.planned_ship_date and orig_ship and alloc.planned_ship_date != orig_ship:
            is_move_up = alloc.planned_ship_date < orig_ship
            comment = (
                "4.Move up - Supplier requested - Container Utilization"
                if is_move_up
                else "11.Push back - Supplier requested - Container Utilization"
            )
            if alloc.po_type == 43:
                target_field = "In Store Date"
                new_date_val = (alloc.planned_instore_date or alloc.planned_ship_date).isoformat()
                date_remark = (remark + "; " if remark else "") + f"Derived from target Ship Date {alloc.planned_ship_date.isoformat()} — double-check Walmart calculator"
            else:
                target_field = "Supplier Ship Date"
                new_date_val = alloc.planned_ship_date.isoformat()
                date_remark = remark

            items.append(RevisionItem(
                batch_id=batch.id,
                po_line_id=alloc.po_line_id,
                supplier_name=SUPPLIER_NAME_DEFAULT,
                buyer_name=buyer,
                po_nbr=alloc.po_nbr,
                po_type=alloc.po_type,
                event_code=alloc.event_code or "",
                po_qty_carton=new_qty,
                po_ship_date=orig_ship,
                instore_date=po.instore_date_original if po else alloc.planned_instore_date,
                item_number=alloc.item_number,
                item_description=alloc.product_desc,
                loading_port=unit.loading_port,
                destination=alloc.destination,
                revised_field=target_field,
                new_value=new_date_val,
                qty_delta=None,
                revision_reason="Supplier - Other",
                rvsn_comment_text=comment,
                request_submit_date=today,
                supplier_remark=date_remark,
            ))
    return items


def build_cancel_items_from_origin_exceptions(
    batch: RevisionBatch,
    exceptions: list[tuple[PoException, PoLine]],
) -> list[RevisionItem]:
    today = date.today()
    items: list[RevisionItem] = []
    for exc, po in exceptions:
        replacement = (exc.payload_json or {}).get("replaced_by_item_number") or "active ID Item#"
        items.append(RevisionItem(
            batch_id=batch.id,
            po_line_id=po.id,
            supplier_name=SUPPLIER_NAME_DEFAULT,
            buyer_name=po.buyer_name or "ANDREW HOYT (AHOYT01)",
            po_nbr=po.po_nbr,
            po_type=po.po_type,
            event_code=po.event_code or "",
            po_qty_carton=po.qty_latest,
            po_ship_date=po.ship_date_latest,
            instore_date=po.instore_date_original,
            item_number=po.item_number,
            item_description=po.product_desc,
            loading_port=po.loading_port,
            destination=po.destination_raw,
            revised_field="PO Cancel",
            new_value="0",
            qty_delta=-po.qty_latest,
            revision_reason="Supplier - Other",
            rvsn_comment_text="41. Cancel - Supplier requested - Item info updated after PO creation",
            request_submit_date=today,
            supplier_remark=f"Wrong CoO ({po.origin_country}) Item#; please cancel & reissue with {replacement}",
        ))
    return items


def draft_buyer_email(batch: RevisionBatch, follow_up: bool = False) -> tuple[str, str]:
    pos = sorted({it.po_nbr for it in batch.items})
    po_preview = ", ".join(pos[:5]) + (f" (+{len(pos) - 5} more)" if len(pos) > 5 else "")
    has_cancel = any(it.revised_field == "PO Cancel" for it in batch.items)
    has_approval = any("Mini approval" in (it.supplier_remark or "") for it in batch.items)
    prefix = "Follow-up: " if follow_up else ""

    if has_cancel:
        subject = f"{prefix}WM{batch.market} {batch.form_type} PO Cancel & Reissue Request (CoO Item#) - {po_preview}"
        intro = "Could you please help cancel the below PO line(s) issued under the legacy origin Item Number and reissue identical PO(s) under the active CoO Indonesia Item Number?"
    else:
        subject = f"{prefix}WM{batch.market} {batch.form_type} FCL Revision Request ({batch.batch_code}) - {po_preview}"
        intro = (
            "Gentle follow-up on the attached PO revision request form for FCL utilization. Could you please review and share your approval so we can proceed with Retail Link Revision Log submission?"
            if follow_up
            else "Please find attached the PO Revision Request Form with updated suggested quantities / ship dates for FCL consolidation."
        )

    lines = [
        f"Hi {batch.email_reviewer.split('/')[0].strip()} & Team,",
        "",
        intro,
        "",
        f"Summary ({len(batch.items)} revision line(s) across {len(pos)} PO(s)):",
    ]
    for it in batch.items[:25]:
        delta_s = f" (delta {it.qty_delta:+d})" if it.qty_delta is not None else ""
        lines.append(
            f"- PO {it.po_nbr} | Type {it.po_type} | Item {it.item_number} ({it.item_description[:28]}) | "
            f"{it.destination} | {it.revised_field} -> {it.new_value}{delta_s}"
        )
    if len(batch.items) > 25:
        lines.append(f"... plus {len(batch.items) - 25} additional line(s) in the attached {batch.form_type} sheet.")

    if has_approval:
        lines.extend([
            "",
            "Special Approval Note: This plan includes cross-port consolidation requiring your written approval email as booking evidence for the nominated forwarder.",
        ])
    lines.extend([
        "",
        "Once approved, we will submit the updates to Retail Link Revision Log accordingly.",
        "Note: Please confirm In-Store Dates on any PO Type 43 lines per Walmart transit calculator.",
        "",
        "Best regards,",
        "Shanghai Phoenix North America Supply Chain Team",
    ])
    return sanitize_text(subject), sanitize_text("\n".join(lines))


def draft_liaison_letter(batch: ContainerBatch, plan: ContainerPlan) -> str:
    """Generate Chinese factory color-sticker liaison letter when settled PO quantities change."""
    touched_rows = []
    for unit in plan.units:
        for it in unit.items:
            final_qty = it.factory_confirmed_qty if it.factory_confirmed_qty is not None else it.sh_suggested_qty
            if it.is_settled and final_qty != it.orig_qty:
                touched_rows.append((unit.container_label, it.po_nbr, it.item_number, it.product_desc, it.orig_qty, final_qty))

    fac_name = "悦驰整车厂 (YC)" if batch.factory_code == "YC" else "丹凤整车厂 (DF)"
    lines = [
        "【工作联络函 · 已排定 PO 数量变更与彩贴核对】",
        f"致：{fac_name}",
        "发函方：上海凤凰进出口 · 北美沃尔玛供应链组",
        f"日期：{date.today().isoformat()}    关联算柜批次：{batch.batch_code}（{plan.strategy_label}）",
        "",
        "一、变更原因",
        "因本次沃尔玛新单/未拼存量单需合拼凑满整柜，需对下列已 Settle 定稿的 PO 数量进行调整。因 PO 彩贴（含 PO 号、车型等信息）一一对应无法挪用，特发本联络函确认并留痕，便于后续彩贴补印/报废核销及成本追溯。",
        "",
        "二、涉及变更明细",
    ]
    if not touched_rows:
        lines.append("（当前方案未改动任何已 Settle 订单数量，无需出具联络函。）")
    else:
        for lbl, po, item, desc, oq, nq in touched_rows:
            lines.append(f"- 柜号 {lbl} | PO {po} | Item {item} | {desc} | 原定 {oq} 台 → 调整为 {nq} 台（差异 {nq - oq:+d} 台）")
    lines.extend([
        "",
        "三、请工厂协助确认",
        "1. 上述 PO 原彩贴及箱唛是否已印制，如有损耗请反馈数量及费用；",
        "2. 调整后的装柜方案与预计货好日期（CRD）是否满足 Ship Date - 7 天要求。",
    ])
    return "\n".join(lines)


Optional_int = int | None
