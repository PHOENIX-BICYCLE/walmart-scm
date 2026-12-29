"""Manual v2.1 order-lifecycle engine, 7-class SLA radar, reverse-flow handlers,
and final authoritative PO LIST generator/exporter for Feishu Kanban integration.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import os
import urllib.request
from collections import Counter, defaultdict
from io import BytesIO, StringIO

from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .batch_lock import FROZEN, summary
from .engines.pipeline import log_audit
from .models import (
    Allocation,
    Batch,
    Bill,
    Event,
    Inspection,
    Plan,
    PoException,
    PoLine,
    Review,
    Revision,
    SkuMaster,
)
from .rbac import BOSS, DOC, FACT, MINI, OPS, emit, get, require, visible
from .writeoff import rcep as compute_rcep

MANUAL_PO_STATUS = {
    "RECEIVED": "📥 已接收",
    "CALCULATING": "🧮 算柜中",
    "ADJUSTING": "🔄 调整中",
    "ORDERED": "🏭 已下要货单",
    "PENDING_INSPECT": "🔍 待验货",
    "SHIPPED": "📦 已出运",
    "CANCELLED": "❌ 已取消",
}

BV_BILL_STATUS_CN = {
    "NONE": "未出账单",
    "DRAFT": "账单草稿待确认",
    "PENDING_PAYMENT": "BV账单待转单证付款",
    "ERP_SUBMITTED": "单证已提ERP付款中",
    "PAID_SLIP_READY": "已付款·单证已转水单",
    "SLIP_SENT_CHASING_INVOICE": "水单已发BV·催开票中",
    "INVOICED_CLOSED": "BV正式发票已回·闭环",
}

PO_LIST_COLUMNS: list[tuple[str, str]] = [
    ("po_status", "PO状态"),
    ("market", "站点"),
    ("category_cn", "品类"),
    ("factory_cn", "工厂"),
    ("batch_id", "批次号"),
    ("po_nbr", "PO号"),
    ("po_line_nbr", "PO行号"),
    ("po_type", "PO类型"),
    ("item_number", "Item NBR"),
    ("vendor_stock_nbr", "车型内部款号"),
    ("description", "车型描述"),
    ("season", "季节款"),
    ("destination_port", "目的港/仓"),
    ("qty_original", "原PO数量"),
    ("qty_final", "最终确认数量"),
    ("qty_delta", "数量差异"),
    ("factory_actual_qty", "工厂实装回填数"),
    ("container_plan", "拼柜方案/柜型"),
    ("ship_date_orig", "原Ship Date"),
    ("ship_date_final", "最终Ship Date"),
    ("close_date", "验货Close Date(+7天)"),
    ("delivery_date", "In Store到店日"),
    ("d7_revlog_status", "D7/RevLog双阶状态"),
    ("erp_order_no", "要货单号(含预测核销)"),
    ("inspection_status", "BV验货结果"),
    ("bv_payment_status", "验货付款与水单状态"),
    ("coo_rcep_status", "产地证(CoO/RCEP)核销"),
    ("sla_warning", "当前预警/卡点"),
    ("next_owner_action", "当前责任角色与下一步"),
]

CATEGORY_CN = {
    "BIKE": "自行车",
    "EBIKE": "锂电",
    "ACCESSORY": "配件",
    "SHIMANO": "禧玛诺",
}
FACTORY_CN = {"YC": "YC 悦驰", "DF": "DF 丹凤"}


def _parse_date(val) -> dt.date | None:
    if isinstance(val, dt.datetime):
        return val.date()
    if isinstance(val, dt.date):
        return val
    if not val:
        return None
    s = str(val).strip()[:10]
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        return None


def _leadtime_threshold_days(season: str) -> int:
    up = (season or "").upper()
    if any(tag in up for tag in ("2026", "2027", "SS26", "SS27", "26", "27")):
        return 90
    return 60


def _batch_aux_maps(db):
    """Preload auxiliary workflow state per batch so PO LIST & SLA run fast."""
    feedback_by_batch: dict[int, dict[str, int]] = defaultdict(dict)
    container_by_line: dict[tuple[int, int], str] = {}
    cancelled_pos_by_batch: dict[int, set[str]] = defaultdict(set)
    for p in db.query(Plan).order_by(Plan.id):
        d = p.data or {}
        act = d.get("action")
        if act == "feedback" and isinstance(d.get("quantities"), dict):
            feedback_by_batch[p.batch_id].update(
                {str(k): int(v) for k, v in d["quantities"].items() if isinstance(v, int)}
            )
        if act == "cancel_po" and d.get("po"):
            cancelled_pos_by_batch[p.batch_id].add(str(d["po"]))
        sol = d.get("solution")
        if isinstance(sol, dict) and isinstance(sol.get("units"), list):
            for u in sol["units"]:
                ucode = f"{u.get('unit_code', 'U1')}({u.get('container_type', '40HQ')})"
                for it in u.get("items") or []:
                    lid = it.get("po_line_id")
                    if lid is not None:
                        container_by_line[(p.batch_id, int(lid))] = ucode

    events_by_batch: dict[int, list[dict]] = defaultdict(list)
    for ev in db.query(Event).order_by(Event.id):
        if ev.batch_id is not None:
            events_by_batch[ev.batch_id].append(ev.data or {})

    bill_status_by_batch: dict[int, str] = {}
    bv_bill_seen: set[int] = set()
    for bl in db.query(Bill).order_by(Bill.id):
        if bl.batch_id is not None:
            bdata = bl.data or {}
            st = bdata.get("status") or "DRAFT"
            if bdata.get("recipient") == "BV":
                bill_status_by_batch[bl.batch_id] = st
                bv_bill_seen.add(bl.batch_id)
            elif bl.batch_id not in bv_bill_seen:
                bill_status_by_batch[bl.batch_id] = st

    alloc_by_key: dict[tuple[int, str, str], list[str]] = defaultdict(list)
    alloc_batches: set[int] = set()
    for a in db.query(Allocation).filter_by(superseded_by=None).order_by(Allocation.id):
        ad = a.data or {}
        alloc_batches.add(a.batch_id)
        ono = ad.get("order_no")
        label = f"{ono}({'预测/虚拟' if ad.get('is_virtual') else '正式'}×{ad.get('qty')})" if ono else f"待建ERP单(缺口×{ad.get('qty')})"
        alloc_by_key[(a.batch_id, str(ad.get("po", "")), str(ad.get("sku", "")))].append(label)

    rev_confirmed: set[tuple[str, str]] = set()
    for rv in db.query(Revision):
        rd = rv.data or {}
        if rd.get("po") and rd.get("sku"):
            rev_confirmed.add((str(rd["po"]), str(rd["sku"])))

    exc_by_line: dict[int, list[PoException]] = defaultdict(list)
    for ex in db.query(PoException):
        if ex.po_line_id:
            exc_by_line[ex.po_line_id].append(ex)

    return {
        "feedback": feedback_by_batch,
        "containers": container_by_line,
        "cancelled_pos": cancelled_pos_by_batch,
        "events": events_by_batch,
        "bills": bill_status_by_batch,
        "alloc_by_key": alloc_by_key,
        "alloc_batches": alloc_batches,
        "rev_confirmed": rev_confirmed,
        "exc_by_line": exc_by_line,
    }


def _resolve_d7_revlog_status(
    market: str,
    batch_status: str,
    qty_delta: int,
    ship_changed: bool,
    po: str,
    sku: str,
    batch_events: list[dict],
    rev_confirmed: set[tuple[str, str]],
) -> str:
    form_name = "D9" if market == "CA" else "D7"
    approver_name = "加区锁单审批人" if market == "CA" else "锁单审批人"
    actions = [e.get("action") for e in batch_events]
    last_mut_idx = -1
    for idx, act in enumerate(actions):
        if act in ("shipdate_delayed", "reject", "edit", "relock"):
            last_mut_idx = idx
    tail_actions = actions[last_mut_idx + 1 :]
    rev_ev = [a for a in tail_actions if a in ("revlog_submit", "revlog_approve")]
    if rev_ev:
        if rev_ev[-1] == "revlog_approve":
            return "✅ RevLog系统终审已通过"
        return "📝 已提RevLog待系统终审"
    if (po, sku) in rev_confirmed and last_mut_idx < 0:
        return "✅ RevLog系统终审已通过"
    if batch_status == "CHANGE_REQUESTED":
        return f"锁后申请变更中({form_name})"
    if batch_status == "UNLOCKED":
        return "已解锁调整中·待重锁"
    if "reject" in tail_actions or ("reject" in actions and batch_status == "PLANNING"):
        return f"{approver_name}驳回{form_name}·待重调重提"
    needs_revision = qty_delta != 0 or ship_changed
    if not needs_revision:
        return "原单一致·无需D7/D9"
    if batch_status in ("DRAFT", "PLANNING"):
        return f"有差异·待出{form_name}报{approver_name}"
    if batch_status == "MINI_REVIEW":
        return f"已提交·等{approver_name}邮件批复{form_name}"
    if batch_status in ("LOCKED", "RELOCKED"):
        return f"{form_name}已批锁单·待提系统RevLog"
    return "待核认"


def _resolve_po_status(
    batch_status: str,
    is_cancelled: bool,
    atd_date: dt.date | None,
    has_alloc: bool,
    inspection: str,
    bill_status: str,
    stage: int,
    was_rejected: bool = False,
) -> str:
    if is_cancelled or batch_status == "CANCELLED":
        return MANUAL_PO_STATUS["CANCELLED"]
    if atd_date is not None or stage >= 7:
        return MANUAL_PO_STATUS["SHIPPED"]
    if batch_status == "DRAFT":
        return MANUAL_PO_STATUS["RECEIVED"]
    if batch_status == "PLANNING":
        return MANUAL_PO_STATUS["ADJUSTING"] if was_rejected else MANUAL_PO_STATUS["CALCULATING"]
    if batch_status in ("MINI_REVIEW", "CHANGE_REQUESTED", "UNLOCKED"):
        return MANUAL_PO_STATUS["ADJUSTING"]
    # LOCKED / RELOCKED
    if inspection == "PASS":
        return MANUAL_PO_STATUS["SHIPPED"]
    if bill_status not in ("NONE", "") or inspection in ("FAIL", "RECHECK"):
        return MANUAL_PO_STATUS["PENDING_INSPECT"]
    if has_alloc:
        return MANUAL_PO_STATUS["ORDERED"]
    return MANUAL_PO_STATUS["ADJUSTING"]


def _resolve_next_action(
    po_status: str,
    batch_id: int,
    factory: str,
    category: str,
    batch_status: str,
    d7_status: str,
    has_alloc: bool,
    inspection: str,
    bill_status: str,
    has_feedback: bool,
) -> str:
    doc_role = "自行车单证" if category == "BIKE" else "锂电与禧玛诺单证"
    fac_role = "丹凤工厂" if factory == "DF" else "悦驰工厂"
    if po_status == MANUAL_PO_STATUS["CANCELLED"]:
        return "已取消闭环（确认工厂停产与预测单冲回）"
    if batch_status == "DRAFT":
        if factory == "DF":
            return f"业务运营：整理发{fac_role}算柜，无变更可直接说「把 {batch_id} 锁单」"
        return f"业务运营：先做SH算柜（说「算一下 {batch_id} 柜子」），无变更直接说「把 {batch_id} 锁单」"
    if batch_status == "PLANNING":
        return f"业务运营：核对算柜数量无误后直接说「把 {batch_id} 锁单」"
    if batch_status == "MINI_REVIEW":
        return f"业务运营：确认后直接说「把 {batch_id} 锁单」或「驳回 {batch_id} 退回重调」"
    if batch_status == "CHANGE_REQUESTED":
        return f"业务运营：核验依据后说「授权解锁 {batch_id}」"
    if batch_status == "UNLOCKED":
        return f"业务运营：修改数量后说「重新锁单 {batch_id}」"
    # LOCKED / RELOCKED
    if "待提系统RevLog" in d7_status:
        return f"业务运营：在Retail Link提Revision Log后说「登记 {batch_id} 已提RevLog」"
    if not has_alloc:
        return f"业务运营/{doc_role}：检查核销预测单并下要货单（说「帮 {batch_id} 核销要货单」）"
    if not has_feedback:
        return f"{fac_role}：拖入算柜返表或说「回填 {batch_id} 实装数量」"
    if bill_status in ("NONE", ""):
        return f"{fac_role}报货好 → 业务运营预约BV验货（说「预约 {batch_id} BV验货」）"
    if bill_status in ("DRAFT", "PENDING_PAYMENT"):
        return f"{doc_role}：提ERP验货付款并转水单（说「登记 {batch_id} 验货水单已付」）"
    if bill_status == "ERP_SUBMITTED":
        return f"{doc_role}：跟进付款后转水单（说「登记 {batch_id} 验货水单已付」）"
    if bill_status == "PAID_SLIP_READY":
        return f"业务运营：发水单给BV并催发票（说「{batch_id} 水单已发BV并催票」）"
    if inspection != "PASS":
        return f"业务运营：验货日后记录结果（说「登记 {batch_id} 验货通过」）"
    return f"{doc_role}/业务运营：周更产地证核销，输出最终版 PO LIST 同步飞书"


def manual_sla_warnings(db, role: str, today: dt.date | None = None) -> list[dict]:
    """Scan all visible batches against Manual Chapter 11 (7 SLA warning types)."""
    require(role)
    ref_day = today or dt.date(2026, 12, 10)
    aux = _batch_aux_maps(db)
    rcep_gaps: dict[int, int] = defaultdict(int)
    if role in (OPS, MINI, BOSS, *DOC):
        for r in compute_rcep(db, role):
            if r.get("gap", 0) > 0:
                rcep_gaps[int(r["batch_id"])] += int(r["gap"])

    warnings: list[dict] = []
    for b in db.query(Batch).order_by(Batch.id):
        if not visible(role, b) or b.status == "CANCELLED":
            continue
        s = summary(b)
        bid = b.id
        ship = _parse_date(s["ship_date"])
        days_to_ship = (ship - ref_day).days if ship else 999
        close_date = (ship + dt.timedelta(days=7)).isoformat() if ship else "—"
        po_lines = [db.get(PoLine, ln["line_id"]) for ln in b.lines]
        po_lines = [x for x in po_lines if x is not None]
        seasons = [x.season for x in po_lines if x.season]
        lead_req = max((_leadtime_threshold_days(ss) for ss in seasons), default=60)
        sample_po = b.lines[0]["po"] if b.lines else "—"
        has_alloc = bid in aux["alloc_batches"]
        has_feedback = bool(aux["feedback"].get(bid))
        bill_st = aux["bills"].get(bid, "NONE")
        evs = aux["events"].get(bid, [])
        ev_actions = [e.get("action") for e in evs]

        # 1. 算柜超时 / 待工厂返表 (Manual §4 & §11)
        if b.status in ("DRAFT", "PLANNING") and not has_feedback:
            if role in FACT or role in (OPS, MINI, BOSS):
                fac_name = FACTORY_CN.get(b.factory, b.factory)
                warnings.append(
                    {
                        "level": "🔴 算柜待办",
                        "type": "CALC_TIMEOUT",
                        "batch_id": bid,
                        "po": sample_po,
                        "waiting_on": fac_name if b.factory == "DF" else f"业务运营 / {fac_name}",
                        "trigger": f"批次 #{bid} 处于{s['status']}，尚未完成{'丹凤工厂算柜返表' if b.factory == 'DF' else '悦驰装柜方案确认'}（超 1-2 天需催办）",
                        "action_prompt": f"回填 {bid} 实装数量" if role in FACT else f"帮我算一下 {bid} 的柜子",
                    }
                )

        # 2. D7/D9 审批超时 & RevLog 双阶漏提预警 (Manual §5 & §11)
        if role not in FACT:
            if b.status == "MINI_REVIEW":
                approver = "加区锁单审批人" if s["market"] == "CA" else "美区锁单审批人"
                warnings.append(
                    {
                        "level": "🟡 D7审批待回",
                        "type": "D7_APPROVAL_TIMEOUT",
                        "batch_id": bid,
                        "po": sample_po,
                        "waiting_on": f"锁单审批人（{approver}）",
                        "trigger": f"批次 #{bid} 待批复 D7/D9 锁单（超过 2 天未回需催促）",
                        "action_prompt": f"审批并锁单 {bid}" if role == MINI else f"生成 {bid} 的 D7 修订表",
                    }
                )
            elif b.status in ("LOCKED", "RELOCKED"):
                has_delta = any(
                    ln["qty"] != (db.get(PoLine, ln["line_id"]).qty_original if db.get(PoLine, ln["line_id"]) else ln["qty"])
                    for ln in b.lines
                )
                if has_delta and "revlog_submit" not in ev_actions and "revlog_approve" not in ev_actions:
                    warnings.append(
                        {
                            "level": "🔴 RevLog漏提风险",
                            "type": "REVLOG_PENDING",
                            "batch_id": bid,
                            "po": sample_po,
                            "waiting_on": "业务运营 → 客户系统终审",
                            "trigger": f"批次 #{bid} 已锁单且数量有调整，尚未在 Retail Link 正式提交 Revision Log",
                            "action_prompt": f"登记 {bid} 已提 Revision Log 单号 RevLog:20261228-{bid}",
                        }
                    )

        # 3. 下单预警：SS24/25 提前 60 天，SS26/27 提前 90 天 (Manual §6 & §11)
        if role not in FACT and not has_alloc and days_to_ship <= lead_req:
            warnings.append(
                {
                    "level": "🟠 下单交期预警",
                    "type": "ORDER_LEADTIME",
                    "batch_id": bid,
                    "po": sample_po,
                    "waiting_on": "业务运营 / 单证",
                    "trigger": f"距 Ship Date({s['ship_date']}) 仅剩 {days_to_ship} 天（该季款要求提前 {lead_req} 天核销预测单并下要货单）",
                    "action_prompt": f"帮 {bid} 核销要货单",
                }
            )

        # 4. 验货提醒 & Close Date 红线 (Ship Date + 7 天，提前 4 工作日；货好早于 Ship Date 前 7 天) (Manual §7 & §11)
        if b.inspection != "PASS" and days_to_ship <= 21:
            warnings.append(
                {
                    "level": "🔴 交期与Close Date" if days_to_ship <= 7 else "🟡 验货预约提醒",
                    "type": "INSPECTION_CLOSE_DATE",
                    "batch_id": bid,
                    "po": sample_po,
                    "waiting_on": FACTORY_CN.get(b.factory, b.factory) if role in FACT else "业务运营 / BV / 单证",
                    "trigger": f"Ship Date {s['ship_date']}（Close Date {close_date}，须提前4工作日验货、货好早于船期7天）；当前验货：{b.inspection}，付款：{BV_BILL_STATUS_CN.get(bill_st, bill_st)}",
                    "action_prompt": (
                        f"{bid} 货好申请验货"
                        if role in FACT
                        else (
                            f"登记 {bid} 验货水单已付"
                            if role in DOC and bill_st in ("DRAFT", "PENDING_PAYMENT", "ERP_SUBMITTED")
                            else f"登记 {bid} 批次验货通过"
                        )
                    ),
                }
            )

        # 5. 邮件超时 / 异常订单并行跟进（Item NBR 错误、缺料预警等）(Manual §3 & §11)
        if role not in FACT:
            line_excs = [
                ex
                for ln in b.lines
                for ex in aux["exc_by_line"].get(ln["line_id"], [])
                if ex.rule_code in ("ORIGIN_MISMATCH", "CHANNEL_MISMATCH", "NEW_ITEM_REORDER")
            ]
            if line_excs:
                ex0 = line_excs[0]
                warnings.append(
                    {
                        "level": "🔴 异常邮件待回",
                        "type": "MAIL_TIMEOUT",
                        "batch_id": bid,
                        "po": ex0.po_nbr,
                        "waiting_on": "沃尔玛买手 / 锁单审批人",
                        "trigger": f"PO {ex0.po_nbr} 命中 {ex0.rule_code}：按手册需照常算柜并行推进，同时盯紧买手重下正确订单邮件回复（超1天催办）",
                        "action_prompt": f"帮我算一下 {bid} 的柜子",
                    }
                )
            if "shortage_alert" in ev_actions:
                warnings.append(
                    {
                        "level": "🔴 工厂缺料/延期预警",
                        "type": "SHORTAGE_OTIF",
                        "batch_id": bid,
                        "po": sample_po,
                        "waiting_on": "业务运营 + 单证查船期",
                        "trigger": f"工厂已上报批次 #{bid} 缺料或交期风险，请按 OTIF 五步法先查替代保期船期或分批拆柜",
                        "action_prompt": f"诊断 {bid} 延期风险与 OTIF 保交期方案",
                    }
                )

        # 6. 产地证周更缺口 (Manual §9 & §11)
        if role in (OPS, MINI, BOSS, *DOC) and rcep_gaps.get(bid, 0) > 0:
            warnings.append(
                {
                    "level": "⚪ 产地证周更缺口",
                    "type": "COO_WEEKLY",
                    "batch_id": bid,
                    "po": sample_po,
                    "waiting_on": "自行车单证" if s["category"] == "BIKE" else "锂电与禧玛诺单证",
                    "trigger": f"批次 #{bid} 存在 {rcep_gaps[bid]} 台整车尚未匹配到有效车架 RCEP/CoO 产地证",
                    "action_prompt": "查一下印尼产地证核销和缺口",
                }
            )

    rank = {"🔴": 0, "🟠": 1, "🟡": 2, "⚪": 3}
    warnings.sort(key=lambda w: (rank.get(w["level"][:1], 9), w["batch_id"]))
    return warnings


def build_final_po_list(
    db,
    role: str,
    batch_id: int | None = None,
    market: str | None = None,
    factory: str | None = None,
    date_scope: dict | str | None = None,
) -> dict:
    """Assemble the single authoritative Final PO LIST for Feishu Kanban integration."""
    require(role, OPS, MINI, BOSS, *DOC)
    aux = _batch_aux_maps(db)
    sku_map = {s.primary_item_number: s for s in db.query(SkuMaster)}
    rcep_by_line: dict[tuple[int, str, str], dict] = {}
    for r in compute_rcep(db, role):
        rcep_by_line[(int(r["batch_id"]), str(r["po"]), str(r["sku"]))] = r

    warnings_by_batch: dict[int, list[str]] = defaultdict(list)
    for w in manual_sla_warnings(db, role):
        warnings_by_batch[int(w["batch_id"])].append(f"{w['level']} {w['type']}")

    scoped_pos: set[str] | None = None
    scope_label: str | None = None
    scope_param: str | None = None
    if date_scope:
        sid_latest = _latest_snapshot_id(db, None)
        all_snap_lines = db.query(PoLine).filter_by(snapshot_id=sid_latest).all() if sid_latest else []
        scope_label, scope_param, matched_lns = _resolve_snapshot_date_scope(all_snap_lines, date_scope)
        scoped_pos = {str(x.po_nbr) for x in matched_lns}

    rows: list[dict] = []
    for b in db.query(Batch).order_by(Batch.id):
        if batch_id is not None and b.id != batch_id:
            continue
        if not visible(role, b):
            continue
        s = summary(b)
        if market and s["market"] != market.upper():
            continue
        if factory and b.factory != factory.upper():
            continue

        evs = aux["events"].get(b.id, [])
        fb_map = aux["feedback"].get(b.id, {})
        bill_st = aux["bills"].get(b.id, "NONE")
        has_alloc = b.id in aux["alloc_batches"]
        cancelled_pos = aux["cancelled_pos"].get(b.id, set())

        # Check if latest event/plan recorded a ship-date change
        delayed_ship = s["ship_date"]
        for ev in evs:
            if ev.get("new_ship_date"):
                delayed_ship = str(ev["new_ship_date"])

        ship_final_dt = _parse_date(delayed_ship)
        close_dt = (ship_final_dt + dt.timedelta(days=7)).isoformat() if ship_final_dt else "—"

        for ln in b.lines:
            lid = ln["line_id"]
            po_obj = db.get(PoLine, lid)
            po_nbr = str(ln["po"])
            if scoped_pos is not None and po_nbr not in scoped_pos:
                continue
            sku_code = str(ln["sku"])
            sku_master = sku_map.get(sku_code)

            qty_orig = po_obj.qty_original if po_obj else int(ln["qty"])
            is_cancelled = b.status == "CANCELLED" or po_nbr in cancelled_pos or int(ln["qty"]) == 0
            fb_qty = fb_map.get(str(lid))
            qty_final = 0 if is_cancelled else (fb_qty if fb_qty is not None and b.status in FROZEN else int(ln["qty"]))
            qty_delta = qty_final - qty_orig
            ship_orig = str(po_obj.ship_date_original or po_obj.ship_date_latest or s["ship_date"]) if po_obj else s["ship_date"]
            ship_changed = ship_orig != delayed_ship

            d7_status = _resolve_d7_revlog_status(
                s["market"],
                b.status,
                qty_delta,
                ship_changed,
                po_nbr,
                sku_code,
                evs,
                aux["rev_confirmed"],
            )
            was_rejected = any(e.get("action") == "reject" for e in evs)
            po_status = _resolve_po_status(
                b.status,
                is_cancelled,
                po_obj.atd_date if po_obj else None,
                has_alloc,
                b.inspection,
                bill_st,
                b.stage,
                was_rejected=was_rejected,
            )
            alloc_labels = aux["alloc_by_key"].get((b.id, po_nbr, sku_code), [])
            erp_order_txt = "；".join(alloc_labels) if alloc_labels else ("已冲回" if is_cancelled else "待核销/待建单")

            if s["category"] not in ("BIKE", "EBIKE"):
                coo_txt = "配件免车架证核销"
            else:
                rc = rcep_by_line.get((b.id, po_nbr, sku_code))
                if not rc:
                    coo_txt = "待核销出运后匹配"
                elif rc["gap"] == 0 and rc["matches"]:
                    certs = ",".join(f"{m['certificate']}×{m['qty']}" for m in rc["matches"][:2])
                    coo_txt = f"已匹配({certs})"
                else:
                    coo_txt = f"缺口 {rc['gap']} 台待补证"

            container_txt = aux["containers"].get((b.id, int(lid))) or (
                "待丹凤算柜返表" if b.factory == "DF" and b.status == "DRAFT" else "待算柜分配"
            )
            warn_list = warnings_by_batch.get(b.id, [])
            warn_txt = " / ".join(warn_list[:2]) if warn_list else "正常"
            next_act = _resolve_next_action(
                po_status,
                b.id,
                b.factory,
                s["category"],
                b.status,
                d7_status,
                has_alloc,
                b.inspection,
                bill_st,
                fb_qty is not None,
            )

            rows.append(
                {
                    "po_status": po_status,
                    "market": s["market"],
                    "category_cn": CATEGORY_CN.get(s["category"], s["category"]),
                    "factory_cn": FACTORY_CN.get(b.factory, b.factory),
                    "batch_id": b.id,
                    "po_nbr": po_nbr,
                    "po_line_nbr": po_obj.po_line_nbr if po_obj else "1",
                    "po_type": po_obj.po_type if po_obj else "40",
                    "item_number": sku_code,
                    "vendor_stock_nbr": (po_obj.vendor_stock_nbr if po_obj and po_obj.vendor_stock_nbr else (sku_master.vendor_stock_nbr if sku_master else "")),
                    "description": (po_obj.description if po_obj and po_obj.description else (sku_master.description if sku_master else "")),
                    "season": (po_obj.season if po_obj and po_obj.season else (sku_master.season if sku_master else "")),
                    "destination_port": s["port"],
                    "qty_original": qty_orig,
                    "qty_final": qty_final,
                    "qty_delta": qty_delta,
                    "factory_actual_qty": fb_qty if fb_qty is not None else "待回填",
                    "container_plan": container_txt,
                    "ship_date_orig": ship_orig,
                    "ship_date_final": delayed_ship,
                    "close_date": close_dt,
                    "delivery_date": s["delivery_date"] or (str(po_obj.instore_date_latest) if po_obj and po_obj.instore_date_latest else ""),
                    "d7_revlog_status": d7_status,
                    "erp_order_no": erp_order_txt,
                    "inspection_status": b.inspection,
                    "bv_payment_status": BV_BILL_STATUS_CN.get(bill_st, bill_st),
                    "coo_rcep_status": coo_txt,
                    "sla_warning": warn_txt,
                    "next_owner_action": next_act,
                }
            )

    rows.sort(key=lambda r: (str(r["ship_date_final"]), int(r["batch_id"]), str(r["po_nbr"]), str(r["item_number"])))
    status_counts = dict(Counter(r["po_status"] for r in rows))
    return {
        "total_lines": len(rows),
        "total_pos": len({r["po_nbr"] for r in rows}),
        "total_batches": len({r["batch_id"] for r in rows}),
        "total_qty_orig": sum(int(r["qty_original"]) for r in rows),
        "total_qty_final": sum(int(r["qty_final"]) for r in rows),
        "status_counts": status_counts,
        "scope_label": scope_label,
        "scope_param": scope_param,
        "columns": [{"key": k, "label": lbl} for k, lbl in PO_LIST_COLUMNS],
        "rows": rows,
        "feishu_bitable_records": [
            {
                "record_key": f"{r['market']}-{r['po_nbr']}-{r['po_line_nbr']}-{r['item_number']}",
                "fields": {lbl: r[k] for k, lbl in PO_LIST_COLUMNS},
            }
            for r in rows
        ],
    }


def export_po_list_bytes(
    db,
    role: str,
    batch_id: int | None = None,
    fmt: str = "xlsx",
    market: str | None = None,
    factory: str | None = None,
    date_scope: dict | str | None = None,
) -> bytes:
    """Serialize the Final PO LIST as formatted XLSX or UTF-8-BOM CSV for Feishu Kanban."""
    data = build_final_po_list(db, role, batch_id=batch_id, market=market, factory=factory, date_scope=date_scope)
    headers = [lbl for _, lbl in PO_LIST_COLUMNS]
    keys = [k for k, _ in PO_LIST_COLUMNS]

    def safe_cell(v):
        if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + v
        return v

    matrix = [[safe_cell(r.get(k, "")) for k in keys] for r in data["rows"]]
    if fmt == "csv":
        s = StringIO()
        writer = csv.writer(s)
        writer.writerow(headers)
        writer.writerows(matrix)
        return s.getvalue().encode("utf-8-sig")

    wb = Workbook()
    ws = wb.active
    ws.title = "最终版PO_LIST(飞书看板)"
    ws.append(headers)
    hdr_fill = PatternFill(start_color="0F4C81", end_color="0F4C81", fill_type="solid")
    hdr_font = Font(color="FFFFFF", bold=True, size=10)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = hdr_fill
        cell.font = hdr_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for row_vals in matrix:
        ws.append(row_vals)

    ws.freeze_panes = "A2"
    for col_idx, (_, lbl) in enumerate(PO_LIST_COLUMNS, start=1):
        width = max(len(lbl) * 2 + 4, 14)
        if col_idx in (11, 23, 24, 28, 29):
            width = 28
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    guide = wb.create_sheet("飞书看板对接说明")
    guide.append(["项目", "说明"])
    guide.append(["唯一标准表定位", "本表由 O-Agent 汇总收单校验、算柜返表、D7/RevLog 双阶审批、要货单核销、BV验货与水单、产地证核销全流程状态自动生成，无任何敏感单价字段。"])
    guide.append(["飞书多维表格一键导入", "在飞书多维表格点击「导入为数据表」选择本 XLSX/CSV，按「PO号 + PO行号 + Item NBR」作为联合索引即可自动渲染各状态看板视图。"])
    guide.append(["飞书 API 自动拉取地址", "GET /api/core/feishu/po-list（携带 X-Role 请求头，直接返回 feishu_bitable_records 标准字段结构）。"])
    guide.append(["生成行数 / PO 数", f"{data['total_lines']} 行 / {data['total_pos']} 个 PO / 最终确认总件数 {data['total_qty_final']} 件"])
    guide.column_dimensions["A"].width = 24
    guide.column_dimensions["B"].width = 92

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def sync_po_list_feishu(
    db,
    role: str,
    batch_id: int | None = None,
    market: str | None = None,
) -> dict:
    """Push or stage the Final PO LIST snapshot for Feishu Kanban / Bitable."""
    require(role, OPS, MINI, *DOC)
    data = build_final_po_list(db, role, batch_id=batch_id, market=market)
    webhook = os.environ.get("FEISHU_WEBHOOK_URL", "").strip()
    pushed = False
    webhook_note = "本地就绪（未配置 FEISHU_WEBHOOK_URL，已生成标准飞书多维表格同步载荷与下载文件）"
    if webhook.startswith(("https://", "http://")):
        card_msg = {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "title": {
                        "tag": "plain_text",
                        "content": f"凤凰北美沃尔玛 · 最终版 PO LIST 已更新（{data['total_pos']} PO / {data['total_qty_final']} 件）",
                    }
                },
                "elements": [
                    {
                        "tag": "div",
                        "text": {
                            "tag": "lark_md",
                            "content": "状态分布："
                            + " · ".join(f"{k} {v}行" for k, v in data["status_counts"].items()),
                        },
                    }
                ],
            },
        }
        try:
            req = urllib.request.Request(
                webhook,
                data=json.dumps(card_msg, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:  # noqa: S310
                pushed = 200 <= resp.status < 300
                webhook_note = f"已推送飞书群机器人（HTTP {resp.status}）"
        except Exception as exc:  # noqa: BLE001
            webhook_note = f"飞书 Webhook 离线降级本地载荷（{type(exc).__name__}）"

    target_batch = None
    if batch_id is not None:
        target_batch = get(db, role, batch_id)
    else:
        target_batch = next((b for b in db.query(Batch).order_by(Batch.id) if visible(role, b)), None)

    feishu_event = None
    if target_batch is not None:
        feishu_event = emit(
            db,
            target_batch,
            role,
            "po_list_sync",
            synced_lines=data["total_lines"],
            synced_pos=data["total_pos"],
            total_qty_final=data["total_qty_final"],
            pushed=pushed,
        )
    else:
        log_audit(db, "feishu", "po_list_sync", "all", f"lines={data['total_lines']}", role)
    db.commit()
    return {
        "synced_lines": data["total_lines"],
        "synced_pos": data["total_pos"],
        "total_batches": data["total_batches"],
        "total_qty_final": data["total_qty_final"],
        "status_counts": data["status_counts"],
        "pushed_webhook": pushed,
        "mode_note": webhook_note,
        "feishu_event": feishu_event,
        "preview_rows": data["rows"][:20],
        "columns": data["columns"],
    }


# ---------------------------------------------------------------------------
# Manual v2.1 Forward & Reverse Workflow Transitions
# ---------------------------------------------------------------------------
def reject_d7_review(db, role: str, batch_id: int, reason: str = "") -> dict:
    """Reverse flow (Manual §5 Step 4B & §12.3): Mini/Sandy disagrees with D7 → back to PLANNING."""
    require(role, MINI, OPS)
    b = get(db, role, batch_id)
    if b.status != "MINI_REVIEW":
        raise HTTPException(409, f"批次 #{batch_id} 当前状态为 {b.status}，仅待锁单审批(MINI_REVIEW)批次可退回重调")
    clean_reason = (reason or "买手反馈需重新调整算柜数量/船期").strip()[:200]
    b.status = "PLANNING"
    db.add(
        Plan(
            batch_id=b.id,
            data={"action": "reject", "reason": clean_reason, "lines": b.lines},
        )
    )
    event = emit(db, b, role, "reject", reason=clean_reason)
    db.commit()
    return {**summary(b), "reason": clean_reason, "feishu_event": event}


def record_revlog_stage(db, role: str, batch_id: int, step: str, ref: str = "") -> dict:
    """Dual-stage D7 → Retail Link Revision Log tracking (Manual §5 Danger Note)."""
    require(role, OPS, MINI, *DOC)
    b = get(db, role, batch_id)
    if step not in ("submit", "approve"):
        raise HTTPException(422, "Revision Log 阶段仅支持 submit / approve")
    clean_ref = (ref or f"RevLog:{b.id}-v{b.version}").strip()[:80]
    action_name = "revlog_submit" if step == "submit" else "revlog_approve"
    if step == "approve":
        delayed_ship = None
        for ev in db.query(Event).filter_by(batch_id=b.id).order_by(Event.id):
            if (ev.data or {}).get("new_ship_date"):
                delayed_ship = str((ev.data or {})["new_ship_date"])
        for ln in b.lines:
            po_obj = db.get(PoLine, ln["line_id"])
            orig_q = po_obj.qty_original if po_obj else ln["qty"]
            if ln["qty"] != orig_q:
                db.add(
                    Revision(
                        batch_id=b.id,
                        data={
                            "po": ln["po"],
                            "sku": ln["sku"],
                            "field": "qty",
                            "value": ln["qty"],
                            "confidence": "A",
                            "ref": clean_ref,
                        },
                    )
                )
            if delayed_ship and (not po_obj or str(po_obj.ship_date_latest) != delayed_ship):
                db.add(
                    Revision(
                        batch_id=b.id,
                        data={
                            "po": ln["po"],
                            "sku": ln["sku"],
                            "field": "ship_date",
                            "value": delayed_ship,
                            "confidence": "A",
                            "ref": clean_ref,
                        },
                    )
                )
    event = emit(db, b, role, action_name, ref=clean_ref)
    db.commit()
    return {**summary(b), "step": step, "ref": clean_ref, "feishu_event": event}


def advance_inspection_payment(db, role: str, batch_id: int, step: str, note: str = "") -> dict:
    """Manual §7 dual-track tracking: BV booking vs ERP payment / bank slip / BV invoice."""
    step_rules = {
        "factory_ready": ((*FACT, OPS), None, "工厂货好并发起验货申请"),
        "book_bv": ((OPS,), "PENDING_PAYMENT", "已在Retail Link预约BV验货（待转单证付款）"),
        "submit_payment": ((*DOC, OPS), "ERP_SUBMITTED", "单证已在ERP提交BV验货费付款申请"),
        "upload_slip": ((*DOC, OPS), "PAID_SLIP_READY", "单证已完成付款并转交银行水单"),
        "send_bv_invoice": ((OPS, *DOC), "SLIP_SENT_CHASING_INVOICE", "已邮件发水单给BV并催开正式发票"),
        "invoice_closed": ((OPS, *DOC), "INVOICED_CLOSED", "已收齐BV正式发票，验货付款闭环"),
    }
    if step not in step_rules:
        raise HTTPException(422, "未知的验货/付款流转步骤")
    allowed_roles, bill_target, step_cn = step_rules[step]
    require(role, *allowed_roles)
    b = get(db, role, batch_id)
    s = summary(b)
    ship_dt = _parse_date(s["ship_date"])
    close_dt = (ship_dt + dt.timedelta(days=7)).isoformat() if ship_dt else "—"
    cargo_deadline = (ship_dt - dt.timedelta(days=7)).isoformat() if ship_dt else "—"

    bills_for_batch = db.query(Bill).filter_by(batch_id=b.id).order_by(Bill.id.desc()).all()
    bill = next((x for x in bills_for_batch if (x.data or {}).get("recipient") == "BV"), None)
    if bill_target:
        if bill is None:
            bill = Bill(
                batch_id=b.id,
                data={"status": bill_target, "recipient": "BV", "note": note[:160]},
            )
            db.add(bill)
            db.flush()
        else:
            bill.data = {**(bill.data or {}), "recipient": "BV", "status": bill_target, "note": note[:160]}
    cur_bill_st = (bill.data or {}).get("status", "NONE") if bill else "NONE"
    event = emit(
        db,
        b,
        role,
        f"bv_{step}",
        step_cn=step_cn,
        bill_status=cur_bill_st,
        close_date=close_dt,
        note=note[:160],
    )
    db.commit()
    return {
        **s,
        "step": step,
        "step_cn": step_cn,
        "bill_status": cur_bill_st,
        "bill_status_cn": BV_BILL_STATUS_CN.get(cur_bill_st, cur_bill_st),
        "close_date": close_dt,
        "cargo_ready_deadline": cargo_deadline,
        "feishu_event": event,
    }


def cancel_order_flow(
    db,
    role: str,
    batch_id: int | None = None,
    po: str | None = None,
    reason: str = "",
) -> dict:
    """Reverse flow (Manual §12.2): 5-step PO cancellation with lock guard, container re-pack & write-off reversal."""
    require(role, OPS, MINI)
    b = None
    if batch_id is not None:
        b = get(db, role, batch_id)
    elif po:
        for cand in db.query(Batch).order_by(Batch.id):
            if visible(role, cand) and any(str(x["po"]) == po for x in cand.lines):
                b = cand
                break
    if b is None:
        raise HTTPException(404, "未找到对应的可见批次或 PO")

    s = summary(b)
    target_pos = {po} if po and any(str(x["po"]) == po for x in b.lines) else {str(x["po"]) for x in b.lines}
    remaining_lines = [x for x in b.lines if str(x["po"]) not in target_pos]
    clean_reason = (reason or "收到沃尔玛取消邮件通知").strip()[:200]

    # Guard: if already FROZEN and not explicitly confirmed yet, stage cancel request first!
    explicitly_confirmed = any(w in clean_reason for w in ("确认取消", "批准取消"))
    if b.status in FROZEN and role != MINI and not explicitly_confirmed:
        db.add(
            Review(
                batch_id=b.id,
                data={"action": "cancel_request", "pos": sorted(target_pos), "reason": clean_reason},
            )
        )
        event = emit(db, b, role, "cancel_requested", pos=sorted(target_pos), reason=clean_reason)
        db.commit()
        return {
            **s,
            "staged_only": True,
            "cancelled_pos": sorted(target_pos),
            "needs_repack": bool(remaining_lines),
            "released_allocations": 0,
            "reason": clean_reason,
            "feishu_event": event,
        }

    # Release active forecast/demand write-off allocations for cancelled POs
    released = 0
    for a in db.query(Allocation).filter_by(batch_id=b.id, superseded_by=None):
        if str((a.data or {}).get("po")) in target_pos:
            a.superseded_by = "CANCELLED"
            released += int((a.data or {}).get("qty", 0))

    for p_no in sorted(target_pos):
        db.add(Plan(batch_id=b.id, data={"action": "cancel_po", "po": p_no, "reason": clean_reason}))

    if remaining_lines:
        # Partial PO cancellation inside a consolidated batch → revert to PLANNING for re-packing!
        b.lines = [{**x, "qty": 0 if str(x["po"]) in target_pos else x["qty"]} for x in b.lines]
        b.status = "PLANNING"
        needs_repack = True
    else:
        b.lines = [{**x, "qty": 0} for x in b.lines]
        b.status = "CANCELLED"
        needs_repack = False

    event = emit(
        db,
        b,
        role,
        "cancel_po",
        pos=sorted(target_pos),
        needs_repack=needs_repack,
        released_qty=released,
        reason=clean_reason,
    )
    db.commit()
    return {
        **summary(b),
        "staged_only": False,
        "cancelled_pos": sorted(target_pos),
        "needs_repack": needs_repack,
        "released_allocations": released,
        "reason": clean_reason,
        "feishu_event": event,
    }


def otif_delay_workflow(
    db,
    role: str,
    batch_id: int,
    mode: str = "diagnose",
    delay_days: int = 0,
    new_ship_date: str | None = None,
    inventory: dict[str, int] | None = None,
    note: str = "",
) -> dict:
    """Manual §12.4 & §12.5: OTIF-first 5-step delay guard, factory shortage alert, doc vessel check, and last-resort Ship Date postponement."""
    if mode == "shortage":
        require(role, *FACT, OPS)
    elif mode == "vessel_check":
        require(role, *DOC, OPS)
    elif mode == "confirm_delay":
        require(role, OPS, MINI)
    else:
        require(role, OPS, MINI, BOSS, *DOC)

    b = get(db, role, batch_id)
    s = summary(b)
    ship_dt = _parse_date(s["ship_date"])
    close_dt = (ship_dt + dt.timedelta(days=7)).isoformat() if ship_dt else "—"
    doc_role = "自行车单证" if s["category"] == "BIKE" else "锂电与禧玛诺单证"
    fac_role = "丹凤工厂" if b.factory == "DF" else "悦驰工厂"

    feishu_event = None
    confirmed_new_ship = None
    if mode == "shortage":
        feishu_event = emit(
            db,
            b,
            role,
            "shortage_alert",
            delay_days=delay_days,
            inventory=inventory or {},
            note=note[:160] or "工厂上报物料缺料/交期风险",
        )
        db.commit()
    elif mode == "vessel_check":
        feishu_event = emit(
            db,
            b,
            role,
            "vessel_check",
            note=note[:160] or "单证已核查替代船期",
        )
        db.commit()
    elif mode == "confirm_delay":
        target_dt = _parse_date(new_ship_date) if new_ship_date else None
        if target_dt is None:
            step_days = delay_days if delay_days > 0 else 7
            if not ship_dt:
                raise HTTPException(422, "当前批次缺少原始船期，请明确指定新船期（如 2027-04-02）")
            target_dt = ship_dt + dt.timedelta(days=step_days)
        actual_days = (target_dt - ship_dt).days if ship_dt else delay_days
        confirmed_new_ship = target_dt.isoformat()
        close_dt = (target_dt + dt.timedelta(days=7)).isoformat()
        feishu_event = emit(
            db,
            b,
            role,
            "shipdate_delayed",
            old_ship_date=s["ship_date"],
            new_ship_date=confirmed_new_ship,
            delay_days=actual_days,
            close_date=close_dt,
            note=note[:160] or f"OTIF五步排查后确认延期至 {confirmed_new_ship}",
        )
        db.commit()

    evs = [e.data or {} for e in db.query(Event).filter_by(batch_id=b.id).order_by(Event.id)]
    vessel_checked = next((e.get("note") for e in reversed(evs) if e.get("action") == "vessel_check"), None)
    shortage_ev = next((e for e in reversed(evs) if e.get("action") == "shortage_alert"), None)
    delay_ev = next((e for e in reversed(evs) if e.get("action") == "shipdate_delayed"), None)
    effective_ship = (delay_ev.get("new_ship_date") if delay_ev else None) or s["ship_date"]
    eff_dt = _parse_date(effective_ship)
    if eff_dt:
        close_dt = (eff_dt + dt.timedelta(days=7)).isoformat()

    steps = [
        {
            "step": "1. 核对风险与Close Date红线",
            "owner": "业务运营",
            "status": "已识别" if shortage_ev or delay_days or delay_ev else "核对中",
            "detail": f"原 Ship Date {s['ship_date']}，当前执行船期 {effective_ship}，验货 Close Date {close_dt}",
        },
        {
            "step": "2. 确认工厂最新货好与ETD",
            "owner": fac_role,
            "status": "工厂已报风险" if shortage_ev else "待工厂确认",
            "detail": (shortage_ev.get("note") if shortage_ev else "确认工厂货好是否早于 Ship Date 前 7 天"),
        },
        {
            "step": "3. 查是否有 On-Time 其他船期",
            "owner": doc_role,
            "status": "已核查" if vessel_checked else "待单证核查",
            "detail": vessel_checked or f"请{doc_role}查询同目的港({s['port']})可保 OTIF 的替代船期",
        },
        {
            "step": "4. 协调工厂赶货或分批拆柜保期",
            "owner": f"业务运营 + {fac_role}",
            "status": "可拆柜试算",
            "detail": f"优先将现有可用库存先拼柜出运保 OTIF，缺口部分单独评估（可说「{b.id} 延期 {delay_days or 7} 天拆柜重算」）",
        },
        {
            "step": "5. 最后选择才走 D7 + RevLog 延期",
            "owner": "业务运营 → 系统终审",
            "status": f"已确认新船期 {effective_ship}·待D7+RevLog闭环" if delay_ev else "兜底方案",
            "detail": "确认无法赶上后：出 D7 邮件报沃尔玛 → 系统提 Revision Log 等终审 → 更新最终版 PO LIST",
        },
    ]
    return {
        **s,
        "mode": mode,
        "old_ship_date": s["ship_date"],
        "new_ship_date": confirmed_new_ship or effective_ship,
        "close_date": close_dt,
        "vessel_checked": vessel_checked,
        "shortage_reported": bool(shortage_ev),
        "otif_steps": steps,
        "feishu_event": feishu_event,
    }


RULE_CN = {
    "ORIGIN_MISMATCH": "产地Item错配（需买手重下新号）",
    "CHANNEL_MISMATCH": "渠道错配（Omni/Store vs Dotcom）",
    "NEW_ITEM_REORDER": "新品首单未出即返单",
    "DIM_ANOMALY": "箱规/体积单位录错（阻塞算柜）",
    "MASTER_MISSING": "主数据缺箱规体积",
    "SHIP_DATE_JUMP": "船期静默跳期（待比对RevLog）",
    "QTY_SILENT_CHANGE": "数量静默变化（待比对RevLog）",
    "LOADING_UNREGISTERED": "未进装柜车型表（按Quote折算）",
}


def _latest_snapshot_id(db, snapshot_id: int | None = None) -> int:
    from .models import OrderSnapshot

    if snapshot_id is not None:
        return int(snapshot_id)
    latest = db.query(OrderSnapshot).order_by(OrderSnapshot.id.desc()).first()
    return int(latest.id) if latest else 2


def _recompute_unlocked_batch_blocks(db) -> int:
    """Recompute line['blocked'] and unit_cbm on all non-FROZEN batches after exception triage/fix."""
    db.flush()
    open_block_lines = {
        x.po_line_id
        for x in db.query(PoException).filter_by(severity="BLOCK", disposition="OPEN")
        if x.po_line_id
    }
    unblocked_batches = 0
    for b in db.query(Batch).order_by(Batch.id):
        if b.status in FROZEN or b.status == "CANCELLED":
            continue
        had_block = any(ln.get("blocked") for ln in b.lines)
        new_lines = []
        changed = False
        for ln in b.lines:
            pl_obj = db.get(PoLine, ln["line_id"])
            cbm = pl_obj.unit_cbm if (pl_obj and pl_obj.unit_cbm) else ln.get("unit_cbm")
            blk = (ln["line_id"] in open_block_lines) or (not cbm) or (int(ln.get("qty") or 0) <= 0)
            if blk != bool(ln.get("blocked")) or cbm != ln.get("unit_cbm"):
                changed = True
            new_lines.append({**ln, "unit_cbm": cbm, "blocked": blk})
        if changed:
            b.lines = new_lines
            if had_block and not any(x["blocked"] for x in new_lines):
                unblocked_batches += 1
    return unblocked_batches


def _resolve_snapshot_date_scope(
    all_lines: list[PoLine], date_scope: dict | str | None
) -> tuple[str | None, str | None, list[PoLine]]:
    """Resolve a structured or compact string PO Create Date scope against actual snapshot PoLines."""
    if not date_scope:
        return None, None, list(all_lines)
    all_dates = sorted({ln.po_create_date for ln in all_lines if ln.po_create_date}, reverse=True)
    latest_dt = all_dates[0] if all_dates else dt.date.today()

    def _to_date(ymd: list[int | None] | tuple[int | None, int, int]) -> dt.date:
        y, m, d = ymd[0], int(ymd[1]), int(ymd[2])
        if y:
            return dt.date(int(y), m, d)
        for cand in all_dates:
            if cand.month == m and cand.day == d:
                return cand
        return dt.date(latest_dt.year, m, d)

    spec: dict
    if isinstance(date_scope, str):
        s = date_scope.strip()
        if not s:
            return None, None, list(all_lines)
        if s == "latest":
            spec = {"mode": "latest"}
        elif ".." in s:
            p1, p2 = s.split("..", 1)
            d1, d2 = dt.date.fromisoformat(p1), dt.date.fromisoformat(p2)
            spec = {"mode": "range", "start": [d1.year, d1.month, d1.day], "end": [d2.year, d2.month, d2.day]}
        elif s.startswith(">="):
            d1 = dt.date.fromisoformat(s[2:])
            spec = {"mode": "since", "start": [d1.year, d1.month, d1.day]}
        elif s.startswith("<="):
            d1 = dt.date.fromisoformat(s[2:])
            spec = {"mode": "until", "end": [d1.year, d1.month, d1.day]}
        elif len(s) == 7 and s[4] == "-":
            yr, mo = int(s[:4]), int(s[5:7])
            spec = {"mode": "month", "month": [yr, mo]}
        else:
            d1 = dt.date.fromisoformat(s)
            spec = {"mode": "exact", "date": [d1.year, d1.month, d1.day]}
    else:
        spec = dict(date_scope)

    mode = spec.get("mode")
    if mode == "latest":
        if not all_dates:
            return "最新下单日", "latest", list(all_lines)
        target = all_dates[0]
        matched = [ln for ln in all_lines if ln.po_create_date == target]
        return f"最新下单日 ({target.isoformat()})", target.isoformat(), matched

    if mode == "exact":
        target = _to_date(spec["date"])
        matched = [ln for ln in all_lines if ln.po_create_date == target]
        return f"PO Create = {target.isoformat()}", target.isoformat(), matched

    if mode == "range":
        d_start = _to_date(spec["start"])
        d_end = _to_date(spec["end"])
        if d_start > d_end:
            d_start, d_end = d_end, d_start
        matched = [ln for ln in all_lines if ln.po_create_date and d_start <= ln.po_create_date <= d_end]
        return (
            f"PO Create {d_start.isoformat()} ~ {d_end.isoformat()}",
            f"{d_start.isoformat()}..{d_end.isoformat()}",
            matched,
        )

    if mode == "since":
        d_start = _to_date(spec["start"])
        matched = [ln for ln in all_lines if ln.po_create_date and ln.po_create_date >= d_start]
        return f"PO Create ≥ {d_start.isoformat()}", f">={d_start.isoformat()}", matched

    if mode == "until":
        d_end = _to_date(spec["end"])
        matched = [ln for ln in all_lines if ln.po_create_date and ln.po_create_date <= d_end]
        return f"PO Create ≤ {d_end.isoformat()}", f"<={d_end.isoformat()}", matched

    if mode == "month":
        yr_raw, mo = spec["month"]
        yr = int(yr_raw) if yr_raw else next((d.year for d in all_dates if d.month == int(mo)), latest_dt.year)
        matched = [
            ln
            for ln in all_lines
            if ln.po_create_date and ln.po_create_date.year == yr and ln.po_create_date.month == int(mo)
        ]
        return f"PO Create = {yr}-{int(mo):02d}月", f"{yr}-{int(mo):02d}", matched

    return None, None, list(all_lines)


def analyze_snapshot_date_scope(
    db,
    role: str,
    *,
    snapshot_id: int | None = None,
    date_scope: dict | str | None = None,
    po: str | None = None,
    sku: str | None = None,
) -> dict:
    """Analyze PO lines and open exceptions scoped to a specific PO Create Date (or PO/SKU), plus recent date distribution."""
    require(role, OPS, MINI, BOSS)
    sid = _latest_snapshot_id(db, snapshot_id)
    all_lines = db.query(PoLine).filter_by(snapshot_id=sid).order_by(PoLine.id).all()
    all_open_excs = db.query(PoException).filter_by(snapshot_id=sid, disposition="OPEN").all()

    excs_by_lid: dict[int, list[PoException]] = defaultdict(list)
    for ex in all_open_excs:
        if ex.po_line_id:
            excs_by_lid[int(ex.po_line_id)].append(ex)

    # Recent PO Create Date buckets (newest 6 dates)
    lines_by_date: dict[dt.date, list[PoLine]] = defaultdict(list)
    for ln in all_lines:
        if ln.po_create_date:
            lines_by_date[ln.po_create_date].append(ln)
    sorted_dates = sorted(lines_by_date.keys(), reverse=True)
    recent_dates = []
    for d in sorted_dates[:6]:
        d_lines = lines_by_date[d]
        d_excs = [e for ln in d_lines for e in excs_by_lid.get(ln.id, [])]
        recent_dates.append(
            {
                "po_create_date": d.isoformat(),
                "po_count": len({ln.po_nbr for ln in d_lines}),
                "line_count": len(d_lines),
                "qty": sum(int(ln.qty_original or 0) for ln in d_lines),
                "open_exceptions": len(d_excs),
                "block_exceptions": sum(1 for e in d_excs if e.severity == "BLOCK"),
            }
        )
    latest_summary = recent_dates[0] if recent_dates else None

    scope_label, scope_param, matched_lines = _resolve_snapshot_date_scope(all_lines, date_scope)
    if po:
        matched_lines = [ln for ln in matched_lines if str(ln.po_nbr) == str(po)]
        scope_label = f"{scope_label + ' · ' if scope_label else ''}PO {po}"
    if sku:
        matched_lines = [ln for ln in matched_lines if str(ln.item_number) == str(sku)]
        scope_label = f"{scope_label + ' · ' if scope_label else ''}SKU {sku}"

    matched_lids = {ln.id for ln in matched_lines}
    matched_pos = sorted({ln.po_nbr for ln in matched_lines})
    scoped_excs = [
        dict(
            id=x.id,
            po=x.po_nbr,
            sku=x.item_number,
            rule=x.rule_code,
            rule_cn=RULE_CN.get(x.rule_code, x.rule_code),
            severity=x.severity,
            message=x.message,
            suggestion=x.suggestion,
            disposition=x.disposition,
        )
        for x in all_open_excs
        if (x.po_line_id in matched_lids) or (x.po_line_id is None and x.po_nbr in set(matched_pos))
    ]

    # Map POs to batches and inspect if clean scoped POs share a container batch with older blocked POs
    po_to_batches: dict[str, list[int]] = defaultdict(list)
    co_packed_notes: list[dict] = []
    matched_pos_set = set(matched_pos)
    for b in db.query(Batch).order_by(Batch.id):
        b_pos = {str(x["po"]) for x in b.lines}
        overlap = sorted(b_pos & matched_pos_set)
        if not overlap:
            continue
        for p_no in overlap:
            if b.id not in po_to_batches[p_no]:
                po_to_batches[p_no].append(b.id)
        older_blocked = [
            f"{x['po']}:{x['sku']}"
            for x in b.lines
            if str(x["po"]) not in matched_pos_set and x.get("blocked")
        ]
        if older_blocked:
            co_packed_notes.append(
                {
                    "batch_id": b.id,
                    "scoped_pos": overlap,
                    "older_blocked_items": older_blocked[:4],
                }
            )

    po_lines_preview = []
    for ln in matched_lines[:30]:
        ln_excs = excs_by_lid.get(ln.id, [])
        bids = po_to_batches.get(ln.po_nbr, [])
        po_lines_preview.append(
            {
                "po_create_date": ln.po_create_date.isoformat() if ln.po_create_date else "—",
                "po": ln.po_nbr,
                "sku": ln.item_number,
                "factory": FACTORY_CN.get(ln.factory_code, ln.factory_code or "—"),
                "qty": int(ln.qty_original or 0),
                "unit_cbm": round(float(ln.unit_cbm or 0), 4),
                "port": ln.destination_port or "—",
                "ship_date": str(ln.ship_date_latest or "—"),
                "batch_id": ("#" + "/#".join(str(i) for i in bids)) if bids else "已出运/不排柜",
                "check_status": (
                    f"❌ {len(ln_excs)}条异常({ln_excs[0].rule_code})"
                    if any(e.severity == "BLOCK" for e in ln_excs)
                    else (f"⚠️ {len(ln_excs)}条提示({ln_excs[0].rule_code})" if ln_excs else "✅ 校验通过(0异常)")
                ),
            }
        )

    return {
        "snapshot_id": sid,
        "total_snapshot_lines": len(all_lines),
        "total_snapshot_pos": len({ln.po_nbr for ln in all_lines}),
        "global_open_exceptions": len(all_open_excs),
        "latest_date_summary": latest_summary,
        "recent_dates": recent_dates,
        "scope_label": scope_label or "全表累计快照",
        "scope_param": scope_param,
        "available_dates": [d.isoformat() for d in sorted_dates[:10]],
        "matched_po_count": len(matched_pos),
        "matched_line_count": len(matched_lines),
        "matched_qty_total": sum(int(ln.qty_original or 0) for ln in matched_lines),
        "matched_pos": matched_pos,
        "matched_batches": sorted({bid for bids in po_to_batches.values() for bid in bids}),
        "co_packed_notes": co_packed_notes,
        "po_lines_preview": po_lines_preview,
        "exceptions": scoped_excs,
    }


def export_exceptions_bytes(
    db,
    role: str,
    snapshot_id: int | None = None,
    fmt: str = "xlsx",
    date_scope: dict | str | None = None,
) -> bytes:
    """Export categorized exceptions + copy-paste buyer error report table (.xlsx or .csv), optionally scoped by PO Create Date."""
    require(role, OPS, MINI, BOSS)
    sid = _latest_snapshot_id(db, snapshot_id)
    all_lines = db.query(PoLine).filter_by(snapshot_id=sid).order_by(PoLine.id).all()
    ln_by_id = {ln.id: ln for ln in all_lines}
    scope_label, _scope_param, matched_lines = _resolve_snapshot_date_scope(all_lines, date_scope)
    matched_lids = {ln.id for ln in matched_lines}
    matched_pos = {ln.po_nbr for ln in matched_lines}

    excs = (
        db.query(PoException)
        .filter_by(snapshot_id=sid)
        .order_by(PoException.disposition, PoException.severity, PoException.rule_code, PoException.po_nbr)
        .all()
    )
    if date_scope:
        excs = [
            x
            for x in excs
            if (x.po_line_id in matched_lids) or (x.po_line_id is None and x.po_nbr in matched_pos)
        ]

    cols = [
        "PO下单日期(PO Create)",
        "处理状态",
        "异常分类",
        "级别",
        "PO号",
        "Item NBR",
        "工厂",
        "目的港",
        "数量",
        "异常原因说明",
        "手册标准处置动作",
        "可复制发买手报错说明(EN)",
    ]
    rows_out = []
    if date_scope and not excs and matched_lines:
        for ln in matched_lines:
            rows_out.append(
                [
                    ln.po_create_date.isoformat() if ln.po_create_date else "—",
                    "✅ 校验通过(0异常)",
                    "无异常",
                    "PASS",
                    ln.po_nbr,
                    ln.item_number,
                    ln.factory_code,
                    ln.destination_port,
                    ln.qty_original,
                    f"{scope_label} 订单主数据、箱规体积({ln.unit_cbm} CBM)、产地与渠道全部校验正常",
                    "可直接进入排柜算柜",
                    "",
                ]
            )
    for ex in excs:
        ln_obj = ln_by_id.get(ex.po_line_id) if ex.po_line_id else None
        create_str = ln_obj.po_create_date.isoformat() if (ln_obj and ln_obj.po_create_date) else "—"
        disp_cn = {
            "OPEN": "🔴 待处理",
            "SENT_TO_D7": "🟡 已出报错邮件·并行算柜中",
            "WAIVED": "🟢 已核认放行",
            "RESOLVED": "✅ 已修正闭环",
        }.get(ex.disposition, ex.disposition)
        en_mail = ""
        if ex.rule_code == "ORIGIN_MISMATCH":
            en_mail = f"PO {ex.po_nbr} (Item {ex.item_number}): Origin item mismatch (ordered under legacy CN item). Please cancel & reissue under active ID item."
        elif ex.rule_code == "CHANNEL_MISMATCH":
            en_mail = f"PO {ex.po_nbr} (Item {ex.item_number}): Channel mismatch vs item attribute. Please confirm or reissue PO."
        elif ex.rule_code == "NEW_ITEM_REORDER":
            en_mail = f"PO {ex.po_nbr} (Item {ex.item_number}): Reorder placed before 1st shipment ATD. Please confirm ship window."
        rows_out.append(
            [
                create_str,
                disp_cn,
                RULE_CN.get(ex.rule_code, ex.rule_code),
                ex.severity,
                ex.po_nbr,
                ex.item_number,
                ex.factory_code,
                ex.destination_port,
                ex.qty,
                ex.message,
                ex.disposition_note or ex.suggestion,
                en_mail,
            ]
        )

    def safe_cell(v):
        if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + v
        return v

    safe_rows = [[safe_cell(v) for v in r] for r in rows_out]
    if fmt == "csv":
        s = StringIO()
        w = csv.writer(s)
        w.writerow(cols)
        w.writerows(safe_rows)
        return s.getvalue().encode("utf-8-sig")

    wb = Workbook()
    ws = wb.active
    ws.title = "订单异常分流与买手报错单"
    hdr_fill = PatternFill("solid", fgColor="1E3A8A")
    hdr_font = Font(color="FFFFFF", bold=True)
    ws.append(cols)
    for cell in ws[1]:
        cell.fill = hdr_fill
        cell.font = hdr_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for r in safe_rows:
        ws.append(r)
    for idx, width in enumerate([20, 18, 24, 10, 14, 14, 10, 20, 10, 44, 34, 52], start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def triage_and_resolve_exceptions(
    db,
    role: str,
    *,
    mode: str,
    sku: str | None = None,
    lwh_cm: tuple[float, float, float] | None = None,
    unit_cbm: float | None = None,
    po: str | None = None,
    batch_id: int | None = None,
    snapshot_id: int | None = None,
    date_scope: dict | str | None = None,
    note: str = "",
) -> dict:
    """Conversational exception handling per Manual §3 & §12.1, optionally scoped to a PO Create Date."""
    sid = _latest_snapshot_id(db, snapshot_id)
    if mode == "guide":
        require(role, OPS, MINI, BOSS)
    else:
        require(role, OPS, MINI)

    scoped_lids: set[int] | None = None
    scope_label: str | None = None
    scope_param: str | None = None
    if date_scope:
        all_lines = db.query(PoLine).filter_by(snapshot_id=sid).all()
        scope_label, scope_param, matched_lns = _resolve_snapshot_date_scope(all_lines, date_scope)
        scoped_lids = {ln.id for ln in matched_lns}

    if mode == "fix_dim":
        if not sku:
            raise HTTPException(422, "请指明要修正箱规的 9 位 Item NBR（如：修正 688933902 箱规 160x27x87）")
        if lwh_cm:
            l_v, w_v, h_v = lwh_cm
            cbm = round((l_v * w_v * h_v) / 1_000_000.0, 4)
        elif unit_cbm is not None:
            l_v = w_v = h_v = None
            cbm = round(float(unit_cbm), 4)
        else:
            raise HTTPException(422, f"请提供车型 {sku} 的正确箱规长宽高（cm）或单台 CBM（如：修正 {sku} 箱规 160x27x87）")
        if not (0.005 <= cbm <= 2.5):
            raise HTTPException(422, f"折算单台体积 {cbm} CBM 超出合理范围（0.005 ~ 2.5 CBM），请核对单位是否为厘米(cm)")

        for sm in db.query(SkuMaster).filter(
            (SkuMaster.primary_item_number == sku)
            | (SkuMaster.cn_item_number == sku)
            | (SkuMaster.id_item_number == sku)
        ):
            if lwh_cm:
                sm.box_l_cm, sm.box_w_cm, sm.box_h_cm = l_v, w_v, h_v
            sm.cbm_actual = cbm
            sm.cbm_booking = cbm
            sm.cbm_source = "MANUAL_FIX"
            sm.dim_anomaly_note = ""

        updated_lines = 0
        for pl_obj in db.query(PoLine).filter_by(item_number=sku):
            pl_obj.unit_cbm = cbm
            pl_obj.line_cbm = round(cbm * (pl_obj.qty_original or 0), 4)
            updated_lines += 1

        resolved_cnt = 0
        fix_note = f"业务对话修正箱规体积为 {cbm} CBM" + (
            f" ({lwh_cm[0]:g}×{lwh_cm[1]:g}×{lwh_cm[2]:g} cm)" if lwh_cm else ""
        )
        for ex in db.query(PoException).filter(
            PoException.item_number == sku,
            PoException.rule_code.in_(("DIM_ANOMALY", "MASTER_MISSING", "LOADING_UNREGISTERED")),
            PoException.disposition == "OPEN",
        ):
            ex.disposition = "RESOLVED"
            ex.disposition_note = fix_note
            resolved_cnt += 1

        unblocked = _recompute_unlocked_batch_blocks(db)
        db.commit()
        remain = db.query(PoException).filter_by(snapshot_id=sid, disposition="OPEN").count()
        return {
            "mode": "fix_dim",
            "sku": sku,
            "unit_cbm": cbm,
            "lwh_cm": lwh_cm,
            "resolved_count": resolved_cnt,
            "updated_po_lines": updated_lines,
            "unblocked_batches": unblocked,
            "remaining_open": remain,
            "scope_label": scope_label,
            "scope_param": scope_param,
        }

    if mode == "mail_draft":
        q = db.query(PoException).filter(
            PoException.snapshot_id == sid,
            PoException.disposition == "OPEN",
            PoException.rule_code.in_(("ORIGIN_MISMATCH", "CHANNEL_MISMATCH", "NEW_ITEM_REORDER")),
        )
        if po:
            q = q.filter(PoException.po_nbr == po)
        if scoped_lids is not None:
            q = q.filter(PoException.po_line_id.in_(scoped_lids))
        targets = q.order_by(PoException.po_nbr).all()
        mail_lines_en = []
        mail_rows = []
        for ex in targets:
            ex.disposition = "SENT_TO_D7"
            ex.disposition_note = "已生成买手报错邮件，按手册§3并行推进算柜"
            mail_rows.append(
                {
                    "po": ex.po_nbr,
                    "sku": ex.item_number,
                    "rule_cn": RULE_CN.get(ex.rule_code, ex.rule_code),
                    "qty": ex.qty,
                    "message": ex.message,
                }
            )
            mail_lines_en.append(
                f"- PO {ex.po_nbr} | Item {ex.item_number} (Qty {ex.qty}): {ex.message}"
            )
        unblocked = _recompute_unlocked_batch_blocks(db)
        db.commit()
        remain = db.query(PoException).filter_by(snapshot_id=sid, disposition="OPEN").count()
        sample_en = "\n".join(mail_lines_en[:12]) or "- (No open buyer-side PO/Item mismatch in selected date scope)"
        if len(mail_lines_en) > 12:
            sample_en += f"\n- ... (Total {len(mail_lines_en)} lines, see attached Excel)"
        email_draft = (
            "Subject: [Action Required] Walmart PO Item/Channel Exception Confirmation - Phoenix\n\n"
            "Hi Buyer Team,\n"
            "During our PO validation on the latest Line Level report, we identified the following PO(s) with Item Origin / Channel / Reorder exceptions:\n"
            f"{sample_en}\n\n"
            "Could you please review and reissue the corrected PO(s)? Meanwhile, we are proceeding with container planning in parallel to protect your ship window.\n"
            "Best regards,\nPhoenix Operations"
        )
        return {
            "mode": "mail_draft",
            "handled_count": len(targets),
            "unblocked_batches": unblocked,
            "remaining_open": remain,
            "email_draft": email_draft,
            "rows": mail_rows[:15],
            "scope_label": scope_label,
            "scope_param": scope_param,
        }

    if mode == "waive":
        q = db.query(PoException).filter(
            PoException.snapshot_id == sid,
            PoException.disposition == "OPEN",
        )
        scope = scope_label or "指定异常"
        if batch_id:
            b = db.get(Batch, batch_id)
            if not b:
                raise HTTPException(404, f"未找到批次 #{batch_id}")
            lids = [int(ln["line_id"]) for ln in b.lines]
            q = q.filter(PoException.po_line_id.in_(lids))
            scope = f"批次 #{batch_id}"
        elif po:
            q = q.filter(PoException.po_nbr == po)
            scope = f"PO {po}"
        elif sku:
            q = q.filter(PoException.item_number == sku)
            scope = f"Item {sku}"
        elif scoped_lids is not None:
            q = q.filter(PoException.po_line_id.in_(scoped_lids), ~PoException.rule_code.in_(("DIM_ANOMALY", "MASTER_MISSING")))
        else:
            q = q.filter(~PoException.rule_code.in_(("DIM_ANOMALY", "MASTER_MISSING")))
            scope = "全部非箱规类告警/阻断"
        targets = q.all()
        clean_note = (note or "业务核认已并行报错跟进，放行算柜").strip()[:180]
        for ex in targets:
            ex.disposition = "WAIVED"
            ex.disposition_note = clean_note
        unblocked = _recompute_unlocked_batch_blocks(db)
        db.commit()
        remain = db.query(PoException).filter_by(snapshot_id=sid, disposition="OPEN").count()
        return {
            "mode": "waive",
            "scope": scope,
            "handled_count": len(targets),
            "unblocked_batches": unblocked,
            "remaining_open": remain,
            "scope_label": scope_label,
            "scope_param": scope_param,
        }

    # mode == "guide": 3-bucket summary + ready batches (scoped if date_scope given)
    open_excs = db.query(PoException).filter_by(snapshot_id=sid, disposition="OPEN").all()
    if scoped_lids is not None:
        open_excs = [x for x in open_excs if x.po_line_id in scoped_lids]
    by_rule = Counter(x.rule_code for x in open_excs)
    dim_skus = sorted({x.item_number for x in open_excs if x.rule_code in ("DIM_ANOMALY", "MASTER_MISSING")})
    buyer_cnt = sum(by_rule[k] for k in ("ORIGIN_MISMATCH", "CHANNEL_MISMATCH", "NEW_ITEM_REORDER"))
    dim_cnt = sum(by_rule[k] for k in ("DIM_ANOMALY", "MASTER_MISSING"))
    rev_cnt = sum(by_rule[k] for k in ("SHIP_DATE_JUMP", "QTY_SILENT_CHANGE"))
    ready_batches = [
        b.id
        for b in db.query(Batch).order_by(Batch.id)
        if b.status in ("DRAFT", "PLANNING", "MINI_REVIEW") and not any(ln.get("blocked") for ln in b.lines)
    ]
    return {
        "mode": "guide",
        "snapshot_id": sid,
        "scope_label": scope_label,
        "scope_param": scope_param,
        "total_open": len(open_excs),
        "buyer_cnt": buyer_cnt,
        "dim_cnt": dim_cnt,
        "dim_skus": dim_skus,
        "rev_cnt": rev_cnt,
        "ready_batch_count": len(ready_batches),
        "sample_ready_batches": ready_batches[:6],
    }


def reset_transactional_test_data(
    db, role: str, *, keep_session_id: str | None = None
) -> dict:
    """Clear all transactional/order test data while preserving all foundational master & reference data."""
    require(role, OPS, MINI, BOSS)
    from .models import (
        AiGatewayLog,
        AuditLog,
        ContainerAllocItem,
        ContainerPlan,
        ContainerPlanVersion,
        ContainerUnit,
        DemandOrderLine,
        DemandWriteoff,
        FactoryReturnLine,
        OrderSnapshot,
        PoSnapshotDiff,
        PortPairRule,
        PortWarehouse,
        RcepCooEntry,
        RevisionBatch,
        RevisionItem,
        Risk,
        RuleConfig,
        SkuItemMapping,
        SlaAlertState,
        TubeShipment,
        Virtual,
    )

    cleared = {
        "snapshots": db.query(OrderSnapshot).count(),
        "po_lines": db.query(PoLine).count(),
        "batches": db.query(Batch).count(),
        "exceptions": db.query(PoException).count(),
        "events": db.query(Event).count(),
    }

    # 1. Delete transactional / order / test workflow tables in FK-safe child->parent order
    for model in (
        ContainerAllocItem,
        ContainerUnit,
        ContainerPlanVersion,
        ContainerPlan,
        FactoryReturnLine,
        RevisionItem,
        RevisionBatch,
        DemandWriteoff,
        Allocation,
        Bill,
        Inspection,
        Event,
        Review,
        Revision,
        Risk,
        Virtual,
        Plan,
        Batch,
        PoException,
        PoSnapshotDiff,
        PoLine,
        OrderSnapshot,
        SlaAlertState,
        AiGatewayLog,
        AuditLog,
    ):
        db.query(model).delete(synchronize_session=False)

    # 2. Clear test chat attachments & old test sessions while keeping current live session if any
    try:
        from backend.agent.models import AGENT_TABLES, AgentAttachment, AgentMessage, AgentSession

        AgentSession.metadata.create_all(bind=db.connection(), tables=AGENT_TABLES, checkfirst=True)
        db.query(AgentAttachment).delete(synchronize_session=False)
        if keep_session_id:
            db.query(AgentMessage).filter(
                AgentMessage.session_id != keep_session_id
            ).delete(synchronize_session=False)
            db.query(AgentSession).filter(
                AgentSession.session_id != keep_session_id
            ).delete(synchronize_session=False)
            cur_sess = (
                db.query(AgentSession)
                .filter(AgentSession.session_id == keep_session_id)
                .first()
            )
            if cur_sess is not None:
                cur_sess.context = {}
        else:
            db.query(AgentMessage).delete(synchronize_session=False)
            db.query(AgentSession).delete(synchronize_session=False)
    except ImportError:
        pass

    # 3. Restore DemandOrderLine foundational forecast ledger remaining quota (undo simulated test write-offs)
    for d in db.query(DemandOrderLine):
        d.qty_written_off_sim = 0
        d.qty_remaining = max(0, int(d.qty_ordered or 0) - int(d.qty_written_off_init or 0))

    db.commit()

    preserved = {
        "skus": db.query(SkuMaster).count(),
        "item_mappings": db.query(SkuItemMapping).count(),
        "ports": db.query(PortWarehouse).count(),
        "port_pair_rules": db.query(PortPairRule).count(),
        "rules": db.query(RuleConfig).count(),
        "demand_ledger_lines": db.query(DemandOrderLine).count(),
        "rcep_coo_entries": db.query(RcepCooEntry).count(),
        "tube_shipments": db.query(TubeShipment).count(),
    }
    return {"cleared": cleared, "preserved": preserved}


def export_clean_sample_line_level_bytes(
    db, role: str, fmt: str = "xlsx"
) -> bytes:
    """Generate a zero-exception, exact-40HQ-fit Walmart Line Level workbook (1 DF BIKE PO + 1 YC EBIKE PO)
    drawn from Phoenix's real SkuMaster so teams can walk through the normal unchanged-order flow from a clean slate.
    """
    require(role, OPS, MINI, BOSS)
    headers = [
        "Department Number",
        "PO Nbr",
        "PO Create Date (MM/DD/YYYY)",
        "PO Type",
        "Lead Time",
        "PO Line Number",
        "Item Number",
        "Vendor Stock #",
        "Product Description",
        "Supplier Name",
        "Buyer Name",
        "PO Item Quantity",
        "Season",
        "Factory",
        "Destination Port",
        "Origin Country",
        "Destination Country",
        "Original Vendor Ship Date (MM/DD/YYYY)",
        "Vendor Ship Date (MM/DD/YYYY)",
        "In Store Date (Original) (MM/DD/YYYY)",
        "In Store Date (MM/DD/YYYY)",
    ]
    specs = [
        # Batch #1: Danfeng BIKE (PO 0112832593, 317 pcs, 68.06 CBM = 1x40HQ 97.9% fill, 0 exceptions)
        ("7", "0112832593", "12/28/2026", "40", 60, "1", "677770287", "23HY7003PHL", "700C OZT GRAVEL FLAT BAR LG", 50, "SPRING 2025", "DANFENG", "ELWOOD STORAGE", "ID", "US", "03/15/2027", "04/22/2027"),
        ("7", "0112832593", "12/28/2026", "40", 60, "2", "677770290", "23HY7001PH", "700C OZARK TRIAL FLAT BAR GRAVEL BIKE", 183, "SPRING 2025", "DANFENG", "ELWOOD STORAGE", "ID", "US", "03/15/2027", "04/22/2027"),
        ("7", "0112832593", "12/28/2026", "40", 60, "3", "677791082", "22AMG7002WD", "700C OZT GRAVEL MD", 84, "SPRING 2025", "DANFENG", "ELWOOD STORAGE", "ID", "US", "03/15/2027", "04/22/2027"),
        # Batch #2: Yuechi EBIKE (PO 0110672516, 243 pcs, 68.90 CBM = 1x40HQ 99.1% fill, 0 exceptions)
        ("7", "0110672516", "12/28/2026", "40", 60, "1", "677619099", "23CF2001YD", "20IN CC FOLDING E-BIKE", 84, "SPRING 2025", "YUECHI", "STATESBORO-STORAGE", "ID", "US", "03/15/2027", "05/15/2027"),
        ("7", "0110672516", "12/28/2026", "40", 60, "2", "677619100", "22CB2702YD", "27.5M CC E-STEP THRU", 100, "SPRING 2025", "YUECHI", "STATESBORO-STORAGE", "ID", "US", "03/15/2027", "05/15/2027"),
        ("7", "0110672516", "12/28/2026", "40", 60, "3", "677619101", "22MB2702YD", "27.5M CC E-COMMUTER", 59, "SPRING 2025", "YUECHI", "STATESBORO-STORAGE", "ID", "US", "03/15/2027", "05/15/2027"),
    ]
    rows = []
    for dept, po, cdt, ptype, lt, lno, item, vs, desc, qty, season, fac, port, coo, dcountry, sdt, isdt in specs:
        sm = db.query(SkuMaster).filter_by(primary_item_number=item).first()
        rows.append(
            [
                dept,
                po,
                cdt,
                ptype,
                lt,
                lno,
                item,
                sm.vendor_stock_nbr if (sm and sm.vendor_stock_nbr) else vs,
                sm.description if (sm and sm.description) else desc,
                "SHANGHAI PHOENIX IMP.& EXP.CO, LTD",
                "MINI",
                qty,
                season,
                fac,
                port,
                coo,
                dcountry,
                sdt,
                sdt,
                isdt,
                isdt,
            ]
        )

    if fmt == "csv":
        s = StringIO()
        w = csv.writer(s)
        w.writerow(headers)
        w.writerows(rows)
        return s.getvalue().encode("utf-8-sig")

    wb = Workbook()
    ws = wb.active
    ws.title = "Line Level"
    hdr_fill = PatternFill("solid", fgColor="0F4C81")
    hdr_font = Font(color="FFFFFF", bold=True)
    ws.append(headers)
    for cell in ws[1]:
        cell.fill = hdr_fill
        cell.font = hdr_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for r in rows:
        ws.append(r)
    for idx in range(1, len(headers) + 1):
        ws.column_dimensions[get_column_letter(idx)].width = 20
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_change_sample_line_level_bytes(
    db, role: str, variant: str = "changes", fmt: str = "xlsx"
) -> bytes:
    """Generate Walmart Line Level sample workbooks for all order-change scenarios:
    - variant='changes': cumulative open-PO sheet keeping #1 & #2 intact while adding #3, #4, #5, #6:
        * Batch #3 (YC EBIKE PO 0130813953, 356 pcs / 136.64 CBM -> container packing qty change + D7 reject/resubmit + RevLog dual-stage + 423 unlock/relock)
        * Batch #4 (DF BIKE PO 0118817052, 256 pcs / 58.75 CBM -> factory shortage + doc vessel check + OTIF 5-step + refit + Ship Date postponement D7/RevLog)
        * Batch #5 (YC EBIKE PO 0120845009, legacy CN item 672194864 -> buyer error email draft & parallel container packing)
        * Batch #6 (DF BIKE consolidated 2-PO batch: PO 0118816957 + PO 0118817012 -> single-PO cancellation + forecast writeoff reversal + auto re-pack remaining PO)
    - variant='silent_diff': simulates Walmart silently modifying already-locked Batch #2 (PO 0110672516 qty 84->70 & ship_date jump 03/15->03/29) to demonstrate 423 lock protection & dual-source Revision Log diff.
    """
    require(role, OPS, MINI, BOSS)
    headers = [
        "Department Number",
        "PO Nbr",
        "PO Create Date (MM/DD/YYYY)",
        "PO Type",
        "Lead Time",
        "PO Line Number",
        "Item Number",
        "Vendor Stock #",
        "Product Description",
        "Supplier Name",
        "Buyer Name",
        "PO Item Quantity",
        "Season",
        "Factory",
        "Destination Port",
        "Origin Country",
        "Destination Country",
        "Original Vendor Ship Date (MM/DD/YYYY)",
        "Vendor Ship Date (MM/DD/YYYY)",
        "In Store Date (Original) (MM/DD/YYYY)",
        "In Store Date (MM/DD/YYYY)",
    ]
    b2_qty1 = 70 if variant == "silent_diff" else 84
    b2_ship = "03/29/2027" if variant == "silent_diff" else "03/15/2027"
    specs = [
        # Normal Batch #1 (DF BIKE PO 0112832593 - kept intact in cumulative Line Level)
        ("7", "0112832593", "12/28/2026", "40", 60, "1", "677770287", "23HY7003PHL", "700C OZT GRAVEL FLAT BAR LG", 50, "SPRING 2025", "DANFENG", "ELWOOD STORAGE", "ID", "US", "03/15/2027", "03/15/2027", "04/22/2027", "04/22/2027"),
        ("7", "0112832593", "12/28/2026", "40", 60, "2", "677770290", "23HY7001PH", "700C OZARK TRIAL FLAT BAR GRAVEL BIKE", 183, "SPRING 2025", "DANFENG", "ELWOOD STORAGE", "ID", "US", "03/15/2027", "03/15/2027", "04/22/2027", "04/22/2027"),
        ("7", "0112832593", "12/28/2026", "40", 60, "3", "677791082", "22AMG7002WD", "700C OZT GRAVEL MD", 84, "SPRING 2025", "DANFENG", "ELWOOD STORAGE", "ID", "US", "03/15/2027", "03/15/2027", "04/22/2027", "04/22/2027"),
        # Normal Batch #2 (YC EBIKE PO 0110672516 - intact in 'changes', silently modified in 'silent_diff')
        ("7", "0110672516", "12/28/2026", "40", 60, "1", "677619099", "23CF2001YD", "20IN CC FOLDING E-BIKE", b2_qty1, "SPRING 2025", "YUECHI", "STATESBORO-STORAGE", "ID", "US", "03/15/2027", b2_ship, "05/15/2027", "05/15/2027"),
        ("7", "0110672516", "12/28/2026", "40", 60, "2", "677619100", "22CB2702YD", "27.5M CC E-STEP THRU", 100, "SPRING 2025", "YUECHI", "STATESBORO-STORAGE", "ID", "US", "03/15/2027", b2_ship, "05/15/2027", "05/15/2027"),
        ("7", "0110672516", "12/28/2026", "40", 60, "3", "677619101", "22MB2702YD", "27.5M CC E-COMMUTER", 59, "SPRING 2025", "YUECHI", "STATESBORO-STORAGE", "ID", "US", "03/15/2027", b2_ship, "05/15/2027", "05/15/2027"),
        # Change Batch #3: YC EBIKE PO 0130813953 (356 pcs / 136.64 CBM -> +5 pcs to fill 2x40HQ, D7 + RevLog + 423 unlock/relock)
        ("7", "0130813953", "12/28/2026", "40", 60, "1", "677619099", "23CF2001YD", "20IN CC FOLDING E-BIKE", 86, "SPRING 2025", "YUECHI", "HOUSTON-STORAGE", "ID", "US", "03/22/2027", "03/22/2027", "05/20/2027", "05/20/2027"),
        ("7", "0130813953", "12/28/2026", "40", 60, "2", "677619100", "22CB2702YD", "27.5M CC E-STEP THRU", 64, "SPRING 2025", "YUECHI", "HOUSTON-STORAGE", "ID", "US", "03/22/2027", "03/22/2027", "05/20/2027", "05/20/2027"),
        ("7", "0130813953", "12/28/2026", "40", 60, "3", "677766873", "23FR2602YD", "26IN OZT FAT E-BIKE", 206, "SPRING 2025", "YUECHI", "HOUSTON-STORAGE", "ID", "US", "03/22/2027", "03/22/2027", "05/20/2027", "05/20/2027"),
        # Change Batch #4: DF BIKE PO 0118817052 (256 pcs -> factory shortage + doc vessel check + OTIF 5-step + Ship Date delay)
        ("7", "0118817052", "12/28/2026", "40", 60, "1", "688696680", "24OZM2703PH", "27.5 OZT RIDGE MTB M", 128, "SPRING 2025", "DANFENG", "MOBILE-STORAGE", "ID", "US", "03/26/2027", "03/26/2027", "05/17/2027", "05/17/2027"),
        ("7", "0118817052", "12/28/2026", "40", 60, "2", "688696678", "24OZL2703PH", "27.5 OZT RIDGE MTB L", 128, "SPRING 2025", "DANFENG", "MOBILE-STORAGE", "ID", "US", "03/26/2027", "03/26/2027", "05/17/2027", "05/17/2027"),
        # Change Batch #5: YC EBIKE PO 0120845009 (legacy CN item 672194864 -> ORIGIN_MISMATCH buyer error email + parallel packing)
        ("7", "0120845009", "12/28/2026", "40", 60, "1", "672194864", "23CC2001YD", "20IN CONCORD STEP THRU E-BIKE", 195, "SPRING 2025", "YUECHI", "ELWOOD STORAGE", "CN", "US", "03/28/2027", "03/28/2027", "05/22/2027", "05/22/2027"),
        # Change Batch #6: DF BIKE Consolidated 2-PO Batch (PO 0118816957 + PO 0118817012 -> cancel 0118817012, reverse writeoff, re-pack 0118816957)
        ("7", "0118816957", "12/28/2026", "40", 60, "1", "688696652", "26OZ2001LB", "20IN OZT KIDS MTB BLUE", 210, "SPRING 2026", "DANFENG", "RIDGEVILLE-STORAGE", "ID", "US", "04/02/2027", "04/02/2027", "05/28/2027", "05/28/2027"),
        ("7", "0118816957", "12/28/2026", "40", 60, "2", "688696653", "26OZ2002LB", "20IN OZT KIDS MTB GREEN", 210, "SPRING 2026", "DANFENG", "RIDGEVILLE-STORAGE", "ID", "US", "04/02/2027", "04/02/2027", "05/28/2027", "05/28/2027"),
        ("7", "0118817012", "12/28/2026", "40", 60, "1", "688696658", "26OZ2402LB", "24IN OZT YOUTH MTB GREY", 160, "SPRING 2026", "DANFENG", "RIDGEVILLE-STORAGE", "ID", "US", "04/02/2027", "04/02/2027", "05/28/2027", "05/28/2027"),
        ("7", "0118817012", "12/28/2026", "40", 60, "2", "688696661", "26OZ2401LB", "24IN OZT YOUTH MTB RED", 160, "SPRING 2026", "DANFENG", "RIDGEVILLE-STORAGE", "ID", "US", "04/02/2027", "04/02/2027", "05/28/2027", "05/28/2027"),
    ]
    rows = []
    for dept, po, cdt, ptype, lt, lno, item, vs, desc, qty, season, fac, port, coo, dcountry, sdt_orig, sdt_lat, isdt_orig, isdt_lat in specs:
        sm = (
            db.query(SkuMaster)
            .filter(
                (SkuMaster.primary_item_number == item)
                | (SkuMaster.cn_item_number == item)
            )
            .first()
        )
        rows.append(
            [
                dept,
                po,
                cdt,
                ptype,
                lt,
                lno,
                item,
                sm.vendor_stock_nbr if (sm and sm.vendor_stock_nbr) else vs,
                sm.description if (sm and sm.description) else desc,
                "SHANGHAI PHOENIX IMP.& EXP.CO, LTD",
                "MINI",
                qty,
                season,
                fac,
                port,
                coo,
                dcountry,
                sdt_orig,
                sdt_lat,
                isdt_orig,
                isdt_lat,
            ]
        )

    if fmt == "csv":
        s = StringIO()
        w = csv.writer(s)
        w.writerow(headers)
        w.writerows(rows)
        return s.getvalue().encode("utf-8-sig")

    wb = Workbook()
    ws = wb.active
    ws.title = "Line Level"
    hdr_fill = PatternFill("solid", fgColor="7C2D12" if variant == "silent_diff" else "1E3A8A")
    hdr_font = Font(color="FFFFFF", bold=True)
    ws.append(headers)
    for cell in ws[1]:
        cell.fill = hdr_fill
        cell.font = hdr_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for r in rows:
        ws.append(r)
    for idx in range(1, len(headers) + 1):
        ws.column_dimensions[get_column_letter(idx)].width = 20
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


